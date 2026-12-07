"""Tests that setup does not wait on slow, independent Indra calls."""

import asyncio
import threading
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant

from custom_components.indra.sessions import SessionHistory

from . import fixtures
from .conftest import mock_api

THIS_MONTH = "sensor.indra_smart_pro_energy_this_month"
IDLE = fixtures.SCENARIOS["idle"]
# What each per-device call answers for the idle charger.
PER_DEVICE_ANSWERS = {
    "get_device_properties": IDLE["properties"],
    "get_telemetry": {},
    "get_solar_status": IDLE["solar"],
    "get_device_telemetry": IDLE["device_telemetry"],
    "get_current_transaction": IDLE["transaction"],
    "get_schedules": IDLE["schedules"],
}
# Long enough for every call to start, short enough that a sequential poll fails fast.
BARRIER_TIMEOUT_SECONDS = 5
# Setup with every call mocked takes well under this; waiting on history would not.
SETUP_TIMEOUT_SECONDS = 5


async def test_setup_loads_while_the_history_is_still_being_read(
    hass: HomeAssistant, config_entry
) -> None:
    """The month sensors fill in later; the charger does not wait for them."""
    release = asyncio.Event()

    async def held_history(self, start, end):
        await release.wait()
        return []

    with mock_api(), patch.object(SessionHistory, "async_get_sessions", held_history):
        config_entry.add_to_hass(hass)
        async with asyncio.timeout(SETUP_TIMEOUT_SECONDS):
            assert await hass.config_entries.async_setup(config_entry.entry_id)
            await hass.async_block_till_done()
        state_while_held = config_entry.state
        month_while_held = hass.states.get(THIS_MONTH).state

        release.set()
        await hass.async_block_till_done(wait_background_tasks=True)

    assert (state_while_held, month_while_held, hass.states.get(THIS_MONTH).state) == (
        ConfigEntryState.LOADED,
        STATE_UNAVAILABLE,
        "0.0",
    )


async def test_per_device_calls_are_made_at_the_same_time(
    hass: HomeAssistant, config_entry
) -> None:
    """Each call waits until every other has started, so a sequential poll fails."""
    barrier = threading.Barrier(len(PER_DEVICE_ANSWERS), timeout=BARRIER_TIMEOUT_SECONDS)
    overrides = {
        name: {"new": _answer_after(barrier, answer)}
        for name, answer in PER_DEVICE_ANSWERS.items()
    }
    with mock_api(**overrides):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED


def _answer_after(barrier: threading.Barrier, answer):
    """An IndraApi method returning ``answer`` once every barrier party has started.

    A plain function, not a Mock: the test harness runs a Mock passed to
    async_add_executor_job inline on the event loop, which would hide the overlap.
    """

    def call(self, *args):
        barrier.wait()
        return answer

    return call
