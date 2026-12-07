"""Tests for the boost, lock and solar switches when a command does not go through.

The API client is mocked: these switches command a real charger.
"""

from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.indra.api import IndraApi, IndraApiError, IndraAuthError
from custom_components.indra.const import DOMAIN

from .conftest import mock_api

BOOST = "switch.indra_smart_pro_boost_charging"
LOCK = "switch.indra_smart_pro_lock_charger"
SOLAR = "switch.indra_smart_pro_solar_matching"

# Every switch action and the API command it sends.
PATHS = [
    (BOOST, "turn_on", "start_boost"),
    (BOOST, "turn_off", "stop_boost"),
    (LOCK, "turn_on", "lock_charger"),
    (LOCK, "turn_off", "unlock_charger"),
    (SOLAR, "turn_on", "enable_solar"),
    (SOLAR, "turn_off", "disable_solar"),
]


async def _setup(hass: HomeAssistant, entry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _switch(hass: HomeAssistant, action: str, entity_id: str) -> None:
    await hass.services.async_call(
        "switch", action, {"entity_id": entity_id}, blocking=True
    )


async def _assert_switch_error(
    hass: HomeAssistant, action: str, entity_id: str, key: str
) -> None:
    """The action fails with ``key`` and the switch shows its reported state again."""
    before = hass.states.get(entity_id).state
    with pytest.raises(HomeAssistantError) as raised:
        await _switch(hass, action, entity_id)
    await hass.async_block_till_done()

    after = hass.states.get(entity_id).state
    assert (raised.value.translation_domain, raised.value.translation_key, after) == (
        DOMAIN,
        key,
        before,
    )


def _flow_sources(hass: HomeAssistant) -> list[str]:
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    return [flow["context"]["source"] for flow in flows]


@pytest.mark.parametrize(("entity_id", "action", "command"), PATHS)
async def test_a_refused_command_reverts_the_switch_and_raises(
    hass: HomeAssistant, config_entry, entity_id: str, action: str, command: str
) -> None:
    with mock_api(**{command: {"return_value": False}}):
        await _setup(hass, config_entry)
        await _assert_switch_error(hass, action, entity_id, "switch_command_refused")


@pytest.mark.parametrize(("entity_id", "action", "command"), PATHS)
async def test_a_command_indra_does_not_answer_reverts_the_switch_and_raises(
    hass: HomeAssistant, config_entry, entity_id: str, action: str, command: str
) -> None:
    """The real client sends the command; only its transport fails."""
    real_command = {"new": getattr(IndraApi, command)}
    unanswered = IndraApiError("timed out")
    with (
        mock_api(**{command: real_command}),
        patch.object(IndraApi, "_request", side_effect=unanswered),
    ):
        await _setup(hass, config_entry)
        await _assert_switch_error(hass, action, entity_id, "switch_command_api_error")


@pytest.mark.parametrize(("entity_id", "action", "command"), PATHS)
async def test_an_expired_login_reverts_the_switch_raises_and_starts_reauth(
    hass: HomeAssistant, config_entry, entity_id: str, action: str, command: str
) -> None:
    with mock_api(
        **{command: {"side_effect": IndraAuthError("401")}},
        refresh_token={"return_value": False},
    ):
        await _setup(hass, config_entry)
        await _assert_switch_error(
            hass, action, entity_id, "switch_command_auth_failed"
        )

    assert _flow_sources(hass) == ["reauth"]


async def test_a_rejected_token_is_refreshed_and_the_command_sent_again(
    hass: HomeAssistant, config_entry
) -> None:
    """A 401 the coordinator would recover from must not make the user log in."""
    rejected_once = {"side_effect": [IndraAuthError("401"), True]}
    with mock_api(start_boost=rejected_once) as mocks:
        await _setup(hass, config_entry)
        await _switch(hass, "turn_on", BOOST)
        await hass.async_block_till_done()
        state = hass.states.get(BOOST).state

    assert (mocks["start_boost"].call_count, state, _flow_sources(hass)) == (
        2,
        "on",
        [],
    )


async def test_a_token_refresh_that_cannot_reach_indra_is_an_api_error(
    hass: HomeAssistant, config_entry
) -> None:
    with mock_api(
        start_boost={"side_effect": IndraAuthError("401")},
        refresh_token={"side_effect": IndraApiError("timed out")},
    ):
        await _setup(hass, config_entry)
        await _assert_switch_error(hass, "turn_on", BOOST, "switch_command_api_error")

    assert _flow_sources(hass) == []


async def test_an_accepted_command_shows_the_requested_state(
    hass: HomeAssistant, config_entry
) -> None:
    with mock_api() as mocks:
        await _setup(hass, config_entry)
        await _switch(hass, "turn_on", LOCK)
        state = hass.states.get(LOCK).state

    assert (mocks["lock_charger"].call_count, state) == (1, "on")
