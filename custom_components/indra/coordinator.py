"""Data coordinator for Indra EV Charger."""

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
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

STORAGE_KEY = f"{DOMAIN}_session_baselines"
STORAGE_VERSION = 1

# What a garbled response raises while being read: a body that is not JSON
# (requests' JSONDecodeError is a ValueError) or JSON of an unexpected shape.
MALFORMED_RESPONSE_ERRORS = (ValueError, TypeError, AttributeError, KeyError)


def charger_uids(device: dr.DeviceEntry) -> set[str]:
    """The Indra device uids a device registry entry stands for."""
    return {uid for domain, uid in device.identifiers if domain == DOMAIN}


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
        self._store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._storage_loaded = False
        self._last_token_refresh_attempt = None

    async def _load_baselines(self) -> None:
        """Load persisted session baselines from disk."""
        if self._storage_loaded:
            return
        stored = await self._store.async_load()
        if stored and isinstance(stored, dict):
            self._session_baselines = stored.get("baselines", {})
            self._prev_cable_connected = stored.get("cable_connected", {})
            _LOGGER.debug("Restored session baselines: %s", self._session_baselines)
        self._storage_loaded = True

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
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="poll_api_error",
                translation_placeholders={"error": str(err)},
            ) from err
        except MALFORMED_RESPONSE_ERRORS as err:
            # Only the type: the message could repeat the response's contents.
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="poll_malformed_response",
                translation_placeholders={"error_type": type(err).__name__},
            ) from err

    async def _fetch_all_devices(self) -> dict[str, Any]:
        """Poll every charger on the account and track session baselines."""
        devices = await self.hass.async_add_executor_job(self.api.get_devices)
        self.devices = devices

        # Chargers are independent, so they are polled at the same time.
        fetched = await asyncio.gather(*(self._fetch_device(d) for d in devices))

        data: dict[str, Any] = {"devices": {}}
        baselines_changed = False
        for device, device_data in zip(devices, fetched, strict=True):
            device_uid = device.get("deviceUID")
            baselines_changed |= self._track_session_baseline(device_uid, device_data)
            device_data["session_energy_baseline"] = self._session_baselines.get(
                device_uid
            )
            data["devices"][device_uid] = device_data

        # Only write to disk when baselines or cable states change
        if baselines_changed:
            await self._save_baselines()
        self._remove_stale_devices(set(data["devices"]))
        return data

    def _remove_stale_devices(self, current_uids: set[str]) -> None:
        """Remove the devices of chargers Indra no longer lists on the account.

        An empty list removes nothing: setup requires a charger, so it is
        likelier a glitch than every charger gone, and removing the devices
        would delete their entities until the next reload.
        """
        if not current_uids:
            return
        registry = dr.async_get(self.hass)
        entry_id = self._entry.entry_id
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            if not charger_uids(device) & current_uids:
                registry.async_update_device(device.id, remove_config_entry_id=entry_id)

    async def _fetch_device(self, device: dict[str, Any]) -> dict[str, Any]:
        """Fetch one charger's properties, telemetry, session and schedules."""
        device_uid = device.get("deviceUID")
        location_uid = device.get("location", {}).get("locationUID")
        run = self.hass.async_add_executor_job

        # None of these depends on another, and each can take up to
        # REQUEST_TIMEOUT, so they are made at the same time. The first
        # error raised reaches _async_update_data unchanged.
        props, telemetry, solar, device_telemetry, current_txn, all_schedules = (
            await asyncio.gather(
                run(self.api.get_device_properties, device_uid),
                self._location_telemetry_job(location_uid),
                run(self.api.get_solar_status, device_uid),
                run(self.api.get_device_telemetry, device_uid),
                run(self.api.get_current_transaction, device_uid),
                run(self.api.get_schedules),
            )
        )

        return {
            "device_info": device,
            "properties": props,
            "telemetry": telemetry,
            "device_telemetry": device_telemetry,
            "current_transaction": current_txn,
            "solar": solar,
            "schedules": [s for s in all_schedules if s.get("deviceUId") == device_uid],
        }

    def _location_telemetry_job(self, location_uid: str | None) -> asyncio.Future:
        """The installation's telemetry, or nothing for a charger with no location.

        A future rather than a coroutine, so nothing is left un-awaited when
        another call in the same gather raises before the gather starts.
        """
        if location_uid:
            return self.hass.async_add_executor_job(self.api.get_telemetry, location_uid)
        no_location = self.hass.loop.create_future()
        no_location.set_result({})
        return no_location

    def _track_session_baseline(self, device_uid: str, device_data: dict[str, Any]) -> bool:
        """Reset the session energy baseline on plug-in and unplug.

        Matches the Cable Connected binary sensor: any cableState other than
        a known-unplugged one (CABLE_STATES_UNPLUGGED) counts as connected,
        so "notCharging" and "disabled" (supplier paused the charge, or
        charging isn't permitted yet) keep the session going.
        Returns True if anything that is persisted changed.
        """
        props = device_data["properties"]
        cable_state = props.get("cableState", {}).get("settingValue") or ""
        cable_connected = cable_state not in CABLE_STATES_UNPLUGGED
        was_connected = self._prev_cable_connected.get(device_uid, False)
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
                translation_domain=DOMAIN,
                translation_key="poll_login_refused_after_refresh",
                translation_placeholders={"error": str(err)},
            ) from err
        _LOGGER.warning("Auth error, attempting token refresh")
        try:
            refreshed = await self.async_refresh_rejected_token()
        except IndraApiError as refresh_err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="token_refresh_failed",
                translation_placeholders={"error": str(refresh_err)},
            ) from refresh_err
        if not refreshed:
            # Indra refused to renew the token: ask the user to log in
            # again rather than failing every poll from now on.
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="poll_login_refused",
                translation_placeholders={"error": str(err)},
            ) from err
        return await self._async_update_data(retry=retry + 1)
