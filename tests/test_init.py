"""Tests for setup, polling failures and recovery."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from homeassistant.const import STATE_UNKNOWN
from homeassistant.helpers.storage import Store

from custom_components.indra.api import IndraApiError, IndraAuthError
from custom_components.indra.const import DOMAIN
from custom_components.indra.coordinator import (
    LEGACY_STORAGE_KEY,
    STORAGE_VERSION,
    storage_key,
)
from custom_components.indra.coordinator import IndraDataUpdateCoordinator
from custom_components.indra.data import IndraRuntimeData
from custom_components.indra.sessions import SessionHistory

from . import fixtures
from .conftest import mock_api

VOLTAGE = "sensor.indra_smart_pro_voltage"
BOOST = "switch.indra_smart_pro_boost_charging"
CABLE = "binary_sensor.indra_smart_pro_cable_connected"
SOLAR = "switch.indra_smart_pro_solar_matching"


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


async def test_failed_command_reverts_switch(hass: HomeAssistant, config_entry) -> None:
    """A boost command that times out (False) must not leave the switch 'on'."""
    with mock_api(start_boost={"return_value": False}) as mocks:
        await _setup(hass, config_entry)
        assert hass.states.get(BOOST).state == "off"
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": BOOST}, blocking=True
        )
        await hass.async_block_till_done()
        mocks["start_boost"].assert_called_once()
        assert hass.states.get(BOOST).state == "off"


async def test_outage_at_startup_retries_without_reauth(
    hass: HomeAssistant, config_entry
) -> None:
    """Indra down at startup (validate and refresh both fail) is not a lapsed login."""
    with mock_api(
        validate_token={"side_effect": IndraApiError("503")},
        refresh_token={"side_effect": IndraApiError("503")},
    ):
        config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        assert config_entry.state is ConfigEntryState.SETUP_RETRY
        assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_schedules_fetched_once_per_poll(hass: HomeAssistant, config_entry) -> None:
    second = {**fixtures.DEVICES[0], "deviceUID": "second-charger"}
    scenario = {**fixtures.SCENARIOS["idle"], "devices": [*fixtures.DEVICES, second]}
    with mock_api(scenario) as mocks:
        await _setup(hass, config_entry)
        assert mocks["get_device_properties"].call_count == 2
        assert mocks["get_schedules"].call_count == 1


async def test_missing_cable_state_is_unknown_and_keeps_baseline(
    hass: HomeAssistant, config_entry
) -> None:
    """A poll without cableState must not count as a plug-in."""
    scenario = fixtures.SCENARIOS["charging"]
    with mock_api(scenario) as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        uid = fixtures.DEVICE_UID
        baseline = coordinator.data["devices"][uid]["session_energy_baseline"]
        assert baseline == 18090123
        assert hass.states.get(CABLE).state == "on"

        props = {k: v for k, v in scenario["properties"].items() if k != "cableState"}
        mocks["get_device_properties"].side_effect = lambda uid: props
        mocks["get_device_telemetry"].side_effect = lambda uid: {
            "data": {"activeEnergyToEv": 18095000}
        }
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(CABLE).state == STATE_UNKNOWN
        assert coordinator.data["devices"][uid]["session_energy_baseline"] == baseline


async def test_baselines_are_stored_per_entry(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    with mock_api(fixtures.SCENARIOS["charging"]):
        await _setup(hass, config_entry)
    stored = hass_storage[storage_key(config_entry.entry_id)]["data"]
    assert stored["baselines"] == {fixtures.DEVICE_UID: 18090123}
    assert LEGACY_STORAGE_KEY not in hass_storage


async def test_legacy_baselines_are_carried_over(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    """A charger plugged in before upgrading keeps its session baseline."""
    hass_storage[LEGACY_STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "key": LEGACY_STORAGE_KEY,
        "data": {
            "baselines": {fixtures.DEVICE_UID: 18000000},
            "cable_connected": {fixtures.DEVICE_UID: True},
        },
    }
    with mock_api(fixtures.SCENARIOS["charging"]):
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        device = coordinator.data["devices"][fixtures.DEVICE_UID]
        assert device["session_energy_baseline"] == 18000000
    assert LEGACY_STORAGE_KEY not in hass_storage


async def test_removing_entry_deletes_its_baselines(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    with mock_api(fixtures.SCENARIOS["charging"]):
        await _setup(hass, config_entry)
        key = storage_key(config_entry.entry_id)
        assert key in hass_storage
        await hass.config_entries.async_remove(config_entry.entry_id)
        await hass.async_block_till_done()
    assert key not in hass_storage
