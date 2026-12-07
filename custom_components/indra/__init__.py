"""Indra EV Charger integration for Home Assistant."""

import logging
from typing import Any

from homeassistant.const import CONF_EMAIL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .api import IndraApi, IndraApiError
from .const import CONF_JWT_TOKEN, CONF_MOBILE_KEY, DOMAIN
from .coordinator import IndraDataUpdateCoordinator, charger_uids
from .data import IndraConfigEntry, IndraRuntimeData
from .history_coordinator import IndraHistoryCoordinator
from .reports import (
    STORAGE_KEY as REPORTS_STORAGE_KEY,
    STORAGE_VERSION as REPORTS_STORAGE_VERSION,
    EnergyReports,
)
from .services import async_setup_services
from .sessions import (
    STORAGE_KEY as SESSIONS_STORAGE_KEY,
    STORAGE_VERSION as SESSIONS_STORAGE_VERSION,
    SessionHistory,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.SWITCH, Platform.BINARY_SENSOR]

HISTORY_FIRST_REFRESH_TASK = f"{DOMAIN} history first refresh"

# Set up from the UI only; there is no YAML configuration.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def _entry_key(key: str, entry: IndraConfigEntry) -> str:
    """Storage key for one account's copy of a cache."""
    return f"{key}.{entry.entry_id}"


async def _async_remove_shared_caches(hass: HomeAssistant) -> None:
    """Delete the caches every account shared before each got its own.

    Both are rebuilt from Indra, so nothing is lost; left alone they would
    sit in .storage unread.
    """
    for version, key in (
        (SESSIONS_STORAGE_VERSION, SESSIONS_STORAGE_KEY),
        (REPORTS_STORAGE_VERSION, REPORTS_STORAGE_KEY),
    ):
        await Store[dict[str, Any]](hass, version, key).async_remove()


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions, once, for all config entries."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: IndraConfigEntry) -> bool:
    """Set up Indra EV Charger from a config entry."""
    api = IndraApi(
        async_get_clientsession(hass),
        email=entry.data[CONF_EMAIL],
        mobile_key=entry.data[CONF_MOBILE_KEY],
        jwt_token=entry.data[CONF_JWT_TOKEN],
    )

    # Validate token, refresh if needed. If the API can't be reached,
    # let Home Assistant retry the setup later.
    try:
        valid = await api.validate_token()
        refreshed = False
        if not valid:
            _LOGGER.info("Token invalid, attempting refresh")
            refreshed = await api.refresh_token()
    except IndraApiError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="setup_api_unreachable",
            translation_placeholders={"error": str(err)},
        ) from err

    if not valid:
        if not refreshed:
            # The token has lapsed and Indra won't renew it. Home Assistant
            # starts the reauth flow, which logs in again by magic link.
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="setup_login_expired"
            )
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_JWT_TOKEN: api.jwt_token,
            },
        )

    # Create coordinator
    coordinator = IndraDataUpdateCoordinator(hass, api, entry)

    # Fetch initial data
    await coordinator.async_config_entry_first_refresh()

    await _async_remove_shared_caches(hass)
    history = SessionHistory(
        hass,
        api,
        Store(hass, SESSIONS_STORAGE_VERSION, _entry_key(SESSIONS_STORAGE_KEY, entry)),
    )
    reports = EnergyReports(
        hass,
        api,
        Store(hass, REPORTS_STORAGE_VERSION, _entry_key(REPORTS_STORAGE_KEY, entry)),
    )
    history_coordinator = IndraHistoryCoordinator(hass, entry, history, reports)
    # The monthly totals are extras, and reading them takes one call per
    # session, so setup does not wait: those sensors stay unavailable until
    # the first read finishes, or until it succeeds after a failure.
    entry.async_create_background_task(
        hass, history_coordinator.async_refresh(), HISTORY_FIRST_REFRESH_TASK
    )

    entry.runtime_data = IndraRuntimeData(
        coordinator=coordinator,
        history=history,
        history_coordinator=history_coordinator,
        reports=reports,
    )

    # Listen for options updates
    entry.async_on_unload(entry.add_update_listener(async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_options_updated(hass: HomeAssistant, entry: IndraConfigEntry) -> None:
    """Handle options update."""
    entry.runtime_data.coordinator.update_interval_from_options()
    _LOGGER.info("Updated scan interval from options")


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: IndraConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing a charger's device only once Indra no longer lists it."""
    current_uids = set(entry.runtime_data.coordinator.data.get("devices", {}))
    return not charger_uids(device) & current_uids


async def async_unload_entry(hass: HomeAssistant, entry: IndraConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
