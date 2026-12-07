"""Tests for how the coordinator treats failures while polling."""

import logging
from copy import deepcopy

import pytest
import requests
from homeassistant import config_entries
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from custom_components.indra.api import IndraAuthError
from custom_components.indra.const import DOMAIN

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
        requests.exceptions.JSONDecodeError("Expecting value", "<html>", 0),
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
