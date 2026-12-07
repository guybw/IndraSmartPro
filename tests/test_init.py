"""Tests for setup, polling failures and recovery."""

from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.indra.api import IndraApi, IndraApiError, IndraAuthError
from custom_components.indra.const import DOMAIN
from custom_components.indra.coordinator import IndraDataUpdateCoordinator
from custom_components.indra.data import IndraRuntimeData
from custom_components.indra.sessions import SessionHistory

from .conftest import mock_api

VOLTAGE = "sensor.indra_smart_pro_voltage"
SOLAR = "switch.indra_smart_pro_solar_matching"
# The cache files every account shared before each got its own.
LEGACY_CACHE_KEYS = ("indra_sessions", "indra_daily_reports")


async def _setup(hass: HomeAssistant, entry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id) is True
    await hass.async_block_till_done()


async def test_setup_and_unload(hass: HomeAssistant, config_entry) -> None:
    with mock_api():
        await _setup(hass, config_entry)
        assert config_entry.state is ConfigEntryState.LOADED
        assert hass.states.get(VOLTAGE).state == "239"
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_coordinator_lives_in_entry_runtime_data(
    hass: HomeAssistant, config_entry
) -> None:
    """Runtime state belongs to the entry, not to hass.data."""
    with mock_api():
        await _setup(hass, config_entry)
        assert isinstance(config_entry.runtime_data, IndraRuntimeData)
        assert isinstance(config_entry.runtime_data.coordinator, IndraDataUpdateCoordinator)
        assert isinstance(config_entry.runtime_data.history, SessionHistory)
        assert DOMAIN not in hass.data


async def test_the_client_uses_home_assistants_shared_web_session(
    hass: HomeAssistant, config_entry
) -> None:
    """Connections are pooled with the rest of Home Assistant, not opened per client."""
    with mock_api(), patch("custom_components.indra.IndraApi", wraps=IndraApi) as client:
        await _setup(hass, config_entry)

    assert client.call_args.args[0] is async_get_clientsession(hass)


async def test_unreachable_api_at_startup_retries(hass: HomeAssistant, config_entry) -> None:
    """A timeout while validating the token means 'try again', not 'failed'."""
    with mock_api(validate_token={"side_effect": IndraApiError("timed out")}):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_first_poll_failure_retries(hass: HomeAssistant, config_entry) -> None:
    with mock_api(get_devices={"side_effect": IndraApiError("timed out")}):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_poll_failure_marks_unavailable_then_recovers(
    hass: HomeAssistant, config_entry
) -> None:
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator

        mocks["get_device_telemetry"].side_effect = IndraApiError("timed out")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.last_update_success is False
        assert hass.states.get(VOLTAGE).state == STATE_UNAVAILABLE

        mocks["get_device_telemetry"].side_effect = None
        mocks["get_device_telemetry"].return_value = {"data": {"voltage": 241}}
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.last_update_success is True
        assert hass.states.get(VOLTAGE).state == "241"


async def test_poll_failure_marks_solar_switch_unavailable(
    hass: HomeAssistant, config_entry
) -> None:
    """The solar switch must not keep showing a stale state when polling fails."""
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        assert hass.states.get(SOLAR).state != STATE_UNAVAILABLE

        mocks["get_devices"].side_effect = IndraApiError("timed out")
        await config_entry.runtime_data.coordinator.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(SOLAR).state == STATE_UNAVAILABLE


async def test_token_refresh_timeout_is_update_failed(hass: HomeAssistant, config_entry) -> None:
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator

        mocks["get_devices"].side_effect = IndraAuthError("expired")
        mocks["refresh_token"].side_effect = IndraApiError("timed out")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert coordinator.last_update_success is False
        assert hass.states.get(VOLTAGE).state == STATE_UNAVAILABLE


async def test_setup_removes_the_caches_all_accounts_used_to_share(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    """Each account now has its own caches; the old shared files are never read again."""
    for key in LEGACY_CACHE_KEYS:
        hass_storage[key] = {"version": 1, "key": key, "data": {}}
    with mock_api():
        await _setup(hass, config_entry)

    assert not set(LEGACY_CACHE_KEYS) & set(hass_storage)
