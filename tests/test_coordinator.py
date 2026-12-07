"""Tests for how the coordinator treats failures while polling."""

import json
import logging
from copy import deepcopy
from datetime import timedelta

import pytest
from homeassistant import config_entries
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from custom_components.indra.api import IndraAuthError
from custom_components.indra.const import CONF_SCAN_INTERVAL, DOMAIN

from . import fixtures
from .conftest import mock_api

VOLTAGE = "sensor.indra_smart_pro_voltage"


async def _setup(hass: HomeAssistant, entry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    "error",
    [
        json.JSONDecodeError("Expecting value", "<html>", 0),
        AttributeError("'str' object has no attribute 'get'"),
    ],
    ids=["body-not-json", "unexpected-shape"],
)
async def test_malformed_response_is_a_failed_update(
    hass: HomeAssistant, config_entry, caplog, error
) -> None:
    """A response Indra garbled is an ordinary failed poll, not a crash."""
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        mocks["get_device_telemetry"].side_effect = error
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert hass.states.get(VOLTAGE).state == STATE_UNAVAILABLE
    assert "Unexpected error fetching" not in caplog.text


async def test_programming_error_is_not_disguised_as_failed_update(
    hass: HomeAssistant, config_entry, caplog
) -> None:
    """A bug must reach the log with its traceback, not as a one-line UpdateFailed."""
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        mocks["get_device_telemetry"].side_effect = RuntimeError("bug")
        caplog.clear()
        with caplog.at_level(logging.ERROR):
            await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert "Unexpected error fetching" in caplog.text
    assert "RuntimeError: bug" in caplog.text


# -- the current session's energy baseline ----------------------------------------

SESSION_ENERGY = "sensor.indra_smart_pro_current_session_energy"
BASELINES_KEY = "indra_session_baselines"
WH_PER_KWH = 1000


def _meter_wh(scenario: str) -> int:
    return fixtures.SCENARIOS[scenario]["device_telemetry"]["data"]["activeEnergyToEv"]


async def test_session_energy_survives_a_restart(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    """Restarting HA mid-charge keeps counting from the plug-in reading."""
    plugged_in_at = _meter_wh("idle")
    hass_storage[BASELINES_KEY] = {
        "version": 1,
        "key": BASELINES_KEY,
        "data": {
            "baselines": {fixtures.DEVICE_UID: plugged_in_at},
            "cable_connected": {fixtures.DEVICE_UID: True},
        },
    }
    with mock_api(fixtures.SCENARIOS["charging"]):
        await _setup(hass, config_entry)

    expected = round((_meter_wh("charging") - plugged_in_at) / WH_PER_KWH, 2)
    assert float(hass.states.get(SESSION_ENERGY).state) == expected


async def test_unplugging_ends_the_session(hass: HomeAssistant, config_entry) -> None:
    """After unplugging, later meter growth isn't added to a finished session."""
    with mock_api(fixtures.SCENARIOS["charging"]) as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator

        unplugged = fixtures.SCENARIOS["idle"]["properties"]
        later = deepcopy(fixtures.SCENARIOS["charging"]["device_telemetry"])
        later["data"]["activeEnergyToEv"] += 5 * WH_PER_KWH
        mocks["get_device_properties"].side_effect = lambda uid: unplugged
        mocks["get_device_telemetry"].side_effect = lambda uid: later
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert float(hass.states.get(SESSION_ENERGY).state) == 0.0


# -- a login Indra keeps refusing ----------------------------------------------------


async def test_token_still_refused_after_refresh_asks_to_log_in_again(
    hass: HomeAssistant, config_entry
) -> None:
    """Refresh succeeds but the poll is refused again: no loop, ask the user."""
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        mocks["get_devices"].side_effect = IndraAuthError("expired")
        mocks["refresh_token"].return_value = True
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert mocks["refresh_token"].call_count == 1
    reauths = [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_REAUTH
    ]
    assert len(reauths) == 1


# -- what each poll asks for ------------------------------------------------------


async def test_each_charger_is_polled_by_its_uid_and_its_sites_telemetry_kept(
    hass: HomeAssistant, config_entry
) -> None:
    site = {"gridPower": 1.5}
    with mock_api(get_telemetry={"return_value": site}) as mocks:
        await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data.coordinator

    per_charger = [
        mocks[name].call_args.args
        for name in (
            "get_device_properties",
            "get_solar_status",
            "get_device_telemetry",
            "get_current_transaction",
        )
    ]
    assert per_charger == [(fixtures.DEVICE_UID,)] * 4
    mocks["get_telemetry"].assert_called_once_with("loc-1")
    assert coordinator.data["devices"][fixtures.DEVICE_UID]["telemetry"] == site


async def test_a_charger_without_a_site_skips_site_telemetry(
    hass: HomeAssistant, config_entry
) -> None:
    devices = [{key: value for key, value in fixtures.DEVICES[0].items() if key != "location"}]
    with mock_api(get_devices={"return_value": devices}) as mocks:
        await _setup(hass, config_entry)

    mocks["get_telemetry"].assert_not_called()
    assert config_entry.runtime_data.coordinator.data["devices"][fixtures.DEVICE_UID]["telemetry"] == {}



async def test_a_charger_listed_without_a_uid_is_a_failed_update(
    hass: HomeAssistant, config_entry
) -> None:
    """Nothing is asked about a charger with no id: the poll fails instead."""
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        mocks["get_devices"].return_value = [
            {key: value for key, value in fixtures.DEVICES[0].items() if key != "deviceUID"}
        ]
        mocks["get_device_properties"].reset_mock()
        await coordinator.async_refresh()

    assert (coordinator.last_update_success, mocks["get_device_properties"].call_count) == (
        False,
        0,
    )

# -- the poll interval ----------------------------------------------------------


async def test_the_poll_interval_follows_the_options(hass: HomeAssistant, config_entry) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_SCAN_INTERVAL: 120})
    with mock_api():
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        at_setup = coordinator.update_interval
        hass.config_entries.async_update_entry(config_entry, options={CONF_SCAN_INTERVAL: 45})
        await hass.async_block_till_done()

    assert (at_setup, coordinator.update_interval) == (
        timedelta(seconds=120),
        timedelta(seconds=45),
    )


# -- what is written to storage ---------------------------------------------------


def _properties(cable_state: str | None) -> dict:
    properties = dict(fixtures.SCENARIOS["idle"]["properties"])
    if cable_state is None:
        del properties["cableState"]
    else:
        properties["cableState"] = {"settingValue": cable_state}
    return properties


async def test_plugging_in_stores_the_baseline_and_cable_state(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        mocks["get_device_properties"].side_effect = lambda uid: _properties("charging")
        await config_entry.runtime_data.coordinator.async_refresh()

    assert hass_storage[BASELINES_KEY]["data"] == {
        "baselines": {fixtures.DEVICE_UID: _meter_wh("idle")},
        "cable_connected": {fixtures.DEVICE_UID: True},
    }


@pytest.mark.parametrize("cable_state", ["unplugged", None], ids=["unplugged", "not-reported"])
async def test_nothing_is_stored_while_nothing_changes(
    hass: HomeAssistant, config_entry, hass_storage, cable_state
) -> None:
    with mock_api(get_device_properties={"side_effect": lambda uid: _properties(cable_state)}):
        await _setup(hass, config_entry)
        await config_entry.runtime_data.coordinator.async_refresh()

    assert BASELINES_KEY not in hass_storage


async def test_one_charger_plugging_in_is_stored_whatever_the_next_one_does(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    other = "99999999-2222-4333-8444-555555555555"
    devices = [*fixtures.DEVICES, {**fixtures.DEVICES[0], "deviceUID": other}]
    plugged = {fixtures.DEVICE_UID: "charging", other: "unplugged"}
    with mock_api(
        get_devices={"return_value": devices},
        get_device_properties={"side_effect": lambda uid: _properties(plugged[uid])},
    ):
        await _setup(hass, config_entry)

    assert hass_storage[BASELINES_KEY]["data"]["cable_connected"] == {fixtures.DEVICE_UID: True}


@pytest.mark.parametrize(
    "stored",
    [{"baselines": {}}, {"cable_connected": {}}],
    ids=["no-cable-states", "no-baselines"],
)
async def test_storage_missing_a_section_still_loads(
    hass: HomeAssistant, config_entry, hass_storage, stored
) -> None:
    hass_storage[BASELINES_KEY] = {"version": 1, "key": BASELINES_KEY, "data": stored}
    with mock_api(fixtures.SCENARIOS["charging"]):
        await _setup(hass, config_entry)

    assert config_entry.runtime_data.coordinator.last_update_success


async def test_plugging_in_without_a_meter_reading_then_unplugging_keeps_polling(
    hass: HomeAssistant, config_entry
) -> None:
    with mock_api(get_device_telemetry={"return_value": {}}) as mocks:
        await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        outcomes = []
        for cable_state in ("charging", "unplugged"):
            mocks["get_device_properties"].side_effect = (
                lambda uid, state=cable_state: _properties(state)
            )
            await coordinator.async_refresh()
            outcomes.append(coordinator.last_update_success)

    assert outcomes == [True, True]


async def test_unplugging_stores_the_cable_as_disconnected(
    hass: HomeAssistant, config_entry, hass_storage
) -> None:
    with mock_api(fixtures.SCENARIOS["charging"]) as mocks:
        await _setup(hass, config_entry)
        mocks["get_device_properties"].side_effect = lambda uid: _properties("unplugged")
        await config_entry.runtime_data.coordinator.async_refresh()

    assert hass_storage[BASELINES_KEY]["data"] == {
        "baselines": {},
        "cable_connected": {fixtures.DEVICE_UID: False},
    }
