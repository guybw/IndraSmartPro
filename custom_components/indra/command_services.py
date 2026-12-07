"""Actions that command the charging session in progress on a charger.

These act on a real charger, so they are offered only as explicit actions
(never as switches an automation might flip by accident). Each one targets
a charger by its Home Assistant device, finds that charger's session in
progress, and sends the command for it.
"""

from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import voluptuous as vol

from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr

from .api import IndraApi, IndraApiError, IndraAuthError
from .const import DOMAIN
from .data import IndraConfigEntry

SERVICE_PAUSE_CHARGING = "pause_charging"
SERVICE_RESUME_CHARGING = "resume_charging"
SERVICE_INTERRUPT_CHARGING = "interrupt_charging"

ATTR_MODE = "mode"
ATTR_LIMIT = "limit"

# The Smart PRO is a 7.4 kW single-phase charger: 7360 W at 230 V is 32 A.
MAX_LIMIT_AMPS = 32

DEVICE_SCHEMA = vol.Schema({vol.Required(ATTR_DEVICE_ID): cv.string})
INTERRUPT_SCHEMA = DEVICE_SCHEMA.extend(
    {
        vol.Required(ATTR_MODE): vol.In(IndraApi.INTERRUPT_MODES),
        vol.Optional(ATTR_LIMIT): vol.All(
            vol.Coerce(float),
            vol.Range(min=0, min_included=False, max=MAX_LIMIT_AMPS),
        ),
    }
)

type SessionCommand = Callable[[IndraApi, str], Awaitable[bool]]


@callback
def async_register_command_services(hass: HomeAssistant) -> None:
    """Register the pause, resume and interrupt charging actions."""
    hass.services.async_register(
        DOMAIN, SERVICE_PAUSE_CHARGING, _async_pause, schema=DEVICE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_RESUME_CHARGING, _async_resume, schema=DEVICE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_INTERRUPT_CHARGING, _async_interrupt, schema=INTERRUPT_SCHEMA
    )


async def _async_pause(call: ServiceCall) -> None:
    """Pause the charger's session in progress."""
    await _async_run_session_command(call, lambda api, uid: api.pause_transaction(uid))


async def _async_resume(call: ServiceCall) -> None:
    """Resume the charger's paused session."""
    await _async_run_session_command(call, lambda api, uid: api.resume_transaction(uid))


async def _async_interrupt(call: ServiceCall) -> None:
    """Switch the charger's session in progress to another mode."""
    mode: str = call.data[ATTR_MODE]
    limit: float | None = call.data.get(ATTR_LIMIT)
    _validate_limit(mode, limit)

    def interrupt(api: IndraApi, session_uid: str) -> Awaitable[bool]:
        return api.interrupt_transaction(session_uid, mode, limit)

    await _async_run_session_command(call, interrupt)


def _validate_limit(mode: str, limit: float | None) -> None:
    """Charge and discharge need a limit; the other modes take none."""
    if mode in IndraApi.INTERRUPT_MODES_WITH_LIMIT and limit is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="interrupt_limit_required",
            translation_placeholders={"mode": mode},
        )
    if mode not in IndraApi.INTERRUPT_MODES_WITH_LIMIT and limit is not None:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="interrupt_limit_not_allowed",
            translation_placeholders={"mode": mode},
        )


async def _async_run_session_command(call: ServiceCall, command: SessionCommand) -> None:
    """Find the targeted charger's session in progress and command it."""
    hass = call.hass
    entry, device_uid = _resolve_charger(hass, call.data[ATTR_DEVICE_ID])
    api = entry.runtime_data.coordinator.api
    session_uid = await _async_call_api(
        hass, entry, partial(_async_active_session_uid, api, device_uid)
    )
    if session_uid is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_charging_session"
        )
    accepted = await _async_call_api(hass, entry, partial(command, api, session_uid))
    if not accepted:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="charging_command_refused",
            translation_placeholders={"service": call.service},
        )
    await entry.runtime_data.coordinator.async_request_refresh()


def _resolve_charger(hass: HomeAssistant, device_id: str) -> tuple[IndraConfigEntry, str]:
    """The loaded config entry and Indra device uid behind a device id."""
    device = dr.async_get(hass).async_get(device_id)
    device_uid = _indra_device_uid(device)
    if device is None or device_uid is None:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="charger_not_found"
        )
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if entry.entry_id in device.config_entries:
            return entry, device_uid
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="charger_not_loaded"
    )


def _indra_device_uid(device: dr.DeviceEntry | None) -> str | None:
    """The Indra device uid in a registry entry's identifiers, if it has one."""
    if device is None:
        return None
    return next(
        (value for domain, value in device.identifiers if domain == DOMAIN), None
    )


async def _async_active_session_uid(api: IndraApi, device_uid: str) -> str | None:
    """The id of the session in progress on ``device_uid``, if there is one."""
    wanted = device_uid.lower()
    for session in await api.get_active_transactions():
        if str(session.get("deviceUid") or "").lower() == wanted and session.get("id"):
            session_uid: str = session["id"]
            return session_uid
    return None


async def _async_call_api(
    hass: HomeAssistant, entry: IndraConfigEntry, job: Callable[[], Awaitable[Any]]
) -> Any:
    """Make an API call, turning its failures into action errors.

    A login Indra still rejects after a token refresh starts the reauth
    flow, as a failed poll would. A ValueError means the API sent an id the
    client refused to put in a URL.
    """
    try:
        return await async_run_with_token_refresh(entry, job)
    except IndraAuthError as err:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="charging_command_auth_failed"
        ) from err
    except (IndraApiError, ValueError) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="charging_command_api_error"
        ) from err


async def async_run_with_token_refresh(
    entry: IndraConfigEntry, job: Callable[[], Awaitable[Any]]
) -> Any:
    """Run ``job``; if Indra rejects the token, renew it once and run it again.

    A rejected request did nothing on the charger, so sending it again is safe.
    """
    try:
        return await job()
    except IndraAuthError:
        if not await entry.runtime_data.coordinator.async_refresh_rejected_token():
            raise
    return await job()
