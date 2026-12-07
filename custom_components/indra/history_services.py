"""The indra.get_sessions action: charging sessions picked by date.

It mirrors the Indra app's history view, listing the sessions that started
on the chosen local days with their totals.
"""

from __future__ import annotations

from collections.abc import Awaitable
from datetime import date
from typing import Any

import voluptuous as vol
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .api import IndraApiError, IndraAuthError
from .command_services import async_run_with_token_refresh
from .const import DOMAIN
from .coordinator import MALFORMED_RESPONSE_ERRORS
from .data import IndraConfigEntry
from .entry_lookup import loaded_indra_entry
from .history_coordinator import EnergySummary
from .sessions import ChargingSession

SERVICE_GET_SESSIONS = "get_sessions"

ATTR_START_DATE = "start_date"
ATTR_END_DATE = "end_date"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

# About three years: room for every session Indra has kept so far, while
# bounding how many monthly indexes and records one call can fetch.
MAX_HISTORY_DAYS = 1100

GET_SESSIONS_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_START_DATE): cv.date,
        vol.Required(ATTR_END_DATE): cv.date,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


@callback
def async_register_history_services(hass: HomeAssistant) -> None:
    """Register indra.get_sessions."""

    async def _get_sessions(call: ServiceCall) -> ServiceResponse:
        start, end = _date_range(call)
        entry = loaded_indra_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
        sessions = await _async_fetch_sessions(hass, entry, start, end)
        return _response(sessions)

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_SESSIONS,
        _get_sessions,
        schema=GET_SESSIONS_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )


def _validation_error(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _date_range(call: ServiceCall) -> tuple[date, date]:
    """The requested days, refused if backwards or longer than allowed."""
    start: date = call.data[ATTR_START_DATE]
    end: date = call.data[ATTR_END_DATE]
    if end < start:
        raise _validation_error("end_date_before_start_date")
    if (end - start).days + 1 > MAX_HISTORY_DAYS:
        raise _validation_error("history_range_too_long", max_days=str(MAX_HISTORY_DAYS))
    return start, end


async def _async_fetch_sessions(
    hass: HomeAssistant, entry: IndraConfigEntry, start: date, end: date
) -> list[ChargingSession]:
    """Read the sessions, turning API failures into user-facing errors.

    A rejected token is renewed once before the reauth flow starts.
    """

    def read() -> Awaitable[list[ChargingSession]]:
        return entry.runtime_data.history.async_get_sessions(start, end)

    try:
        result: list[ChargingSession] = await async_run_with_token_refresh(entry, read)
        return result
    except IndraAuthError as err:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="history_auth_failed"
        ) from err
    except IndraApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="history_unavailable"
        ) from err
    except MALFORMED_RESPONSE_ERRORS as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="history_malformed"
        ) from err


def _response(sessions: list[ChargingSession]) -> dict[str, Any]:
    """The action's response: every session plus totals for the range."""
    summary = EnergySummary.of(sessions)
    return {
        "sessions": [session.as_dict() for session in sessions],
        "count": summary.session_count,
        "total_energy_kwh": summary.energy_kwh,
        "energy_kwh_by_charge_owner": summary.energy_kwh_by_charge_owner,
    }
