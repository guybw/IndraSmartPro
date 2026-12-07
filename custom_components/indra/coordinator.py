"""Data coordinator for Indra EV Charger."""

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IndraApi, IndraApiError, IndraAuthError
from .const import (
    CONF_JWT_TOKEN,
    TOKEN_REFRESH_BEFORE,
    TOKEN_REFRESH_RETRY,
    CABLE_STATES_UNPLUGGED,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

# One file per config entry: with two Indra accounts a shared file let each
# account's save overwrite the other's baselines. LEGACY_STORAGE_KEY is the
# shared file older versions wrote; it is read once to carry baselines over.
LEGACY_STORAGE_KEY = f"{DOMAIN}_session_baselines"
STORAGE_VERSION = 1

# What a garbled response raises while being read: a body that is not JSON
# (requests' JSONDecodeError is a ValueError) or JSON of an unexpected shape.
MALFORMED_RESPONSE_ERRORS = (ValueError, TypeError, AttributeError, KeyError)


def storage_key(entry_id: str) -> str:
    """The Store key holding one config entry's session baselines."""
    return f"{LEGACY_STORAGE_KEY}.{entry_id}"


class IndraDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to manage data updates from Indra API."""

    def __init__(
        self, hass: HomeAssistant, api: IndraApi, entry: ConfigEntry
    ) -> None:
        """Initialize the coordinator."""
        self._entry = entry
        scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api = api
        self.devices: list[dict[str, Any]] = []
        # Track session energy baselines (activeEnergyToEv at plug-in)
        self._session_baselines: dict[str, float | None] = {}
        self._prev_cable_connected: dict[str, bool] = {}
        self._store = Store(hass, STORAGE_VERSION, storage_key(entry.entry_id))
        self._storage_loaded = False
        self._last_token_refresh_attempt = None

    async def _load_baselines(self) -> None:
        """Load persisted session baselines from disk."""
        if self._storage_loaded:
            return
        stored = await self._store.async_load()
        if stored is None:
            stored = await self._migrate_legacy_baselines()
        if stored and isinstance(stored, dict):
            self._session_baselines = stored.get("baselines", {})
            self._prev_cable_connected = stored.get("cable_connected", {})
            _LOGGER.debug("Restored session baselines: %s", self._session_baselines)
        self._storage_loaded = True

    async def _migrate_legacy_baselines(self) -> dict[str, Any] | None:
        """Read the shared baselines file older versions wrote.

        Its keys are charger IDs, so another account's chargers in it are
        simply never looked up. It is removed once no other Indra entry
        could still need it.
        """
        legacy = Store(self.hass, STORAGE_VERSION, LEGACY_STORAGE_KEY)
        stored = await legacy.async_load()
        if stored is None:
            return None
        if len(self.hass.config_entries.async_entries(DOMAIN)) <= 1:
            await legacy.async_remove()
        return stored

    async def _save_baselines(self) -> None:
        """Persist session baselines to disk."""
        await self._store.async_save({
            "baselines": self._session_baselines,
            "cable_connected": self._prev_cable_connected,
        })

    def _save_token(self) -> None:
        """Store the API's current token in the config entry.

        The token is refreshed in memory; without this, setup would start
        from the old (eventually expired) token after every restart.
        """
        if self.api.jwt_token and self._entry.data.get(CONF_JWT_TOKEN) != self.api.jwt_token:
            self.hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, CONF_JWT_TOKEN: self.api.jwt_token},
            )

    async def async_refresh_rejected_token(self) -> bool:
        """Ask Indra to renew a token it has just rejected, and keep the new one.

        Returns whether Indra issued one. Raises IndraApiError if Indra
        could not be reached.
        """
        refreshed = await self.hass.async_add_executor_job(self.api.refresh_token)
        if refreshed:
            self._save_token()
        return refreshed

    async def _refresh_token_if_due(self) -> None:
        """Refresh the token before it expires, and keep the new one."""
        expiry = self.api.token_expiry()
        now = dt_util.utcnow()
        if expiry is None or expiry - now > TOKEN_REFRESH_BEFORE:
            return
        last = self._last_token_refresh_attempt
        if last is not None and now - last < TOKEN_REFRESH_RETRY:
            return
        self._last_token_refresh_attempt = now
        try:
            refreshed = await self.hass.async_add_executor_job(self.api.refresh_token)
        except IndraApiError as err:
            _LOGGER.warning("Token refresh failed, will retry: %s", err)
            return
        if not refreshed:
            _LOGGER.warning(
                "Token refresh was refused; the current token expires %s", expiry
            )
            return
        self._save_token()
        new_expiry = self.api.token_expiry()
        if new_expiry is None or new_expiry <= expiry:
            _LOGGER.warning(
                "Token refreshed, but the new one doesn't expire later "
                "(was %s, now %s)",
                expiry,
                new_expiry,
            )
        else:
            _LOGGER.info(
                "Token refreshed; it expired %s, now expires %s", expiry, new_expiry
            )

    def update_interval_from_options(self) -> None:
        """Update the scan interval from config entry options."""
        scan_interval = self._entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        self.update_interval = timedelta(seconds=scan_interval)

    async def _async_update_data(self, retry: int = 0) -> dict[str, Any]:
        """Fetch data from API."""
        await self._load_baselines()

        if not retry:
            await self._refresh_token_if_due()

        try:
            return await self._fetch_all_devices()
        except IndraAuthError as err:
            return await self._recover_from_auth_error(err, retry)
        except IndraApiError as err:
            raise UpdateFailed(f"Error fetching data: {err}") from err
        except MALFORMED_RESPONSE_ERRORS as err:
            raise UpdateFailed(
                f"Indra sent a response that could not be read: {type(err).__name__}"
            ) from err

    async def _fetch_all_devices(self) -> dict[str, Any]:
        """Poll every charger on the account and track session baselines."""
        devices = await self.hass.async_add_executor_job(self.api.get_devices)
        self.devices = devices

        data: dict[str, Any] = {"devices": {}}
        baselines_changed = False
        # The schedule list covers the whole account, so fetch it once per
        # poll rather than once per charger.
        all_schedules = await self.hass.async_add_executor_job(self.api.get_schedules)
        for device in devices:
            device_uid = device.get("deviceUID")
            device_data = await self._fetch_device(device, all_schedules)
            baselines_changed |= self._track_session_baseline(device_uid, device_data)
            device_data["session_energy_baseline"] = self._session_baselines.get(
                device_uid
            )
            data["devices"][device_uid] = device_data

        # Only write to disk when baselines or cable states change
        if baselines_changed:
            await self._save_baselines()
        return data

    async def _fetch_device(
        self, device: dict[str, Any], all_schedules: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Fetch one charger's properties, telemetry, session and schedules."""
        device_uid = device.get("deviceUID")
        location_uid = device.get("location", {}).get("locationUID")
        run = self.hass.async_add_executor_job

        props = await run(self.api.get_device_properties, device_uid)
        telemetry = await run(self.api.get_telemetry, location_uid) if location_uid else {}
        solar = await run(self.api.get_solar_status, device_uid)
        device_telemetry = await run(self.api.get_device_telemetry, device_uid)
        current_txn = await run(self.api.get_current_transaction, device_uid)

        return {
            "device_info": device,
            "properties": props,
            "telemetry": telemetry,
            "device_telemetry": device_telemetry,
            "current_transaction": current_txn,
            "solar": solar,
            "schedules": [s for s in all_schedules if s.get("deviceUId") == device_uid],
        }

    def _track_session_baseline(self, device_uid: str, device_data: dict[str, Any]) -> bool:
        """Reset the session energy baseline on plug-in and unplug.

        Matches the Cable Connected binary sensor: any cableState other than
        a known-unplugged one (CABLE_STATES_UNPLUGGED) counts as connected,
        so "notCharging" and "disabled" (supplier paused the charge, or
        charging isn't permitted yet) keep the session going. A missing
        cableState says nothing about the cable, so the last known state is
        kept rather than read as "plugged in".
        Returns True if anything that is persisted changed.
        """
        props = device_data["properties"]
        cable_state = props.get("cableState", {}).get("settingValue") or ""
        was_connected = self._prev_cable_connected.get(device_uid, False)
        if cable_state:
            cable_connected = cable_state not in CABLE_STATES_UNPLUGGED
        else:
            cable_connected = was_connected
        if cable_connected == was_connected:
            return False

        self._prev_cable_connected[device_uid] = cable_connected
        if not cable_connected:
            self._session_baselines.pop(device_uid, None)
            _LOGGER.debug("Cable unplugged, cleared baseline")
            return True
        current_energy_wh = (
            device_data["device_telemetry"].get("data", {}).get("activeEnergyToEv")
        )
        if current_energy_wh is not None:
            self._session_baselines[device_uid] = current_energy_wh
            _LOGGER.debug("Cable plugged in, baseline: %s Wh", current_energy_wh)
        return True

    async def _recover_from_auth_error(
        self, err: IndraAuthError, retry: int
    ) -> dict[str, Any]:
        """Refresh the token once and poll again, or ask the user to log in."""
        # Only once, to avoid an unbounded retry loop if the API keeps
        # reporting the refreshed token as invalid (e.g. a persistent
        # server-side auth problem).
        if retry:
            raise ConfigEntryAuthFailed(
                f"Authentication failed after refresh: {err}"
            ) from err
        _LOGGER.warning("Auth error, attempting token refresh")
        try:
            refreshed = await self.async_refresh_rejected_token()
        except IndraApiError as refresh_err:
            raise UpdateFailed(f"Token refresh failed: {refresh_err}") from refresh_err
        if not refreshed:
            # Indra refused to renew the token: ask the user to log in
            # again rather than failing every poll from now on.
            raise ConfigEntryAuthFailed(f"Authentication failed: {err}") from err
        return await self._async_update_data(retry=retry + 1)
