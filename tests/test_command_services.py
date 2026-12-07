"""Tests for the pause, resume and interrupt charging actions.

The API client is mocked throughout: these actions command a real charger,
so nothing here may reach a network host.
"""

from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.indra.api import IndraApiError, IndraAuthError
from custom_components.indra.command_services import (
    SERVICE_INTERRUPT_CHARGING,
    SERVICE_PAUSE_CHARGING,
    SERVICE_RESUME_CHARGING,
    async_register_command_services,
)
from custom_components.indra.const import DOMAIN

from . import fixtures
from .conftest import mock_api
from .errors import assert_translated

SESSION_UID = "0a1b2c3d-0000-4000-8000-00000000c0de"
OTHER_DEVICE_UID = "99999999-2222-4333-8444-555555555555"
ACTIVE_HERE = {"id": SESSION_UID, "deviceUid": fixtures.DEVICE_UID, "version": "1"}
ACTIVE_ELSEWHERE = {
    "id": "0a1b2c3d-0000-4000-8000-0000000000ff",
    "deviceUid": OTHER_DEVICE_UID,
}
COMMANDS = {
    "pause_transaction": {"return_value": True},
    "resume_transaction": {"return_value": True},
    "interrupt_transaction": {"return_value": True},
}


def _api_mocks(active=(ACTIVE_ELSEWHERE, ACTIVE_HERE), **overrides):
    """mock_api with an active-sessions list and accepting session commands."""
    methods = {"get_active_transactions": {"return_value": list(active)}, **COMMANDS}
    methods.update(overrides)
    return mock_api(**methods)


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    """Load the entry (which registers the actions); return the charger's device id."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device = dr.async_get(hass).async_get_device({(DOMAIN, fixtures.DEVICE_UID)})
    return device.id


async def _call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call(DOMAIN, service, data, blocking=True)


# -- success --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "method"),
    [
        (SERVICE_PAUSE_CHARGING, "pause_transaction"),
        (SERVICE_RESUME_CHARGING, "resume_transaction"),
    ],
)
async def test_pause_and_resume_command_this_chargers_active_session(
    hass: HomeAssistant, config_entry, service, method
) -> None:
    with _api_mocks() as mocks:
        device_id = await _setup(hass, config_entry)
        await _call(hass, service, device_id=device_id)

    mocks[method].assert_called_once_with(SESSION_UID)


async def test_interrupt_passes_mode_and_limit_for_this_chargers_session(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks() as mocks:
        device_id = await _setup(hass, config_entry)
        await _call(
            hass, SERVICE_INTERRUPT_CHARGING, device_id=device_id, mode="charge", limit=16
        )

    mocks["interrupt_transaction"].assert_called_once_with(SESSION_UID, "charge", 16.0)


async def test_interrupt_without_a_limit_passes_none(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks() as mocks:
        device_id = await _setup(hass, config_entry)
        await _call(hass, SERVICE_INTERRUPT_CHARGING, device_id=device_id, mode="clear")

    mocks["interrupt_transaction"].assert_called_once_with(SESSION_UID, "clear", None)


async def test_active_session_is_matched_whatever_the_uid_case(
    hass: HomeAssistant, config_entry
) -> None:
    # The fixture uid is all digits, so it needs letters for case to matter.
    lettered = "abcdef12-2222-4333-8444-5555555555ab"
    devices = [{**fixtures.DEVICES[0], "deviceUID": lettered}]
    upper = {**ACTIVE_HERE, "deviceUid": lettered.upper()}
    with _api_mocks(active=[upper], get_devices={"return_value": devices}) as mocks:
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        device = dr.async_get(hass).async_get_device({(DOMAIN, lettered)})
        await _call(hass, SERVICE_PAUSE_CHARGING, device_id=device.id)

    mocks["pause_transaction"].assert_called_once_with(SESSION_UID)


async def test_a_successful_command_requests_a_coordinator_refresh(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks():
        device_id = await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        with patch.object(coordinator, "async_request_refresh", AsyncMock()) as refresh:
            await _call(hass, SERVICE_PAUSE_CHARGING, device_id=device_id)

    refresh.assert_awaited_once()


async def test_registering_the_actions_creates_all_three(hass: HomeAssistant) -> None:
    async_register_command_services(hass)

    for service in (
        SERVICE_PAUSE_CHARGING, SERVICE_RESUME_CHARGING, SERVICE_INTERRUPT_CHARGING
    ):
        assert hass.services.has_service(DOMAIN, service)


# -- bad input: ServiceValidationError, and no command is sent ------------------


async def _assert_validation_error(
    hass, mocks, translation_key, service=SERVICE_PAUSE_CHARGING, placeholders=None, **data
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, service, **data)
    assert_translated(err.value, translation_key, **(placeholders or {}))
    for method in COMMANDS:
        mocks[method].assert_not_called()


async def test_no_session_in_progress_on_this_charger_is_a_validation_error(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks(active=[ACTIVE_ELSEWHERE]) as mocks:
        device_id = await _setup(hass, config_entry)
        await _assert_validation_error(
            hass, mocks, "no_charging_session", device_id=device_id
        )


async def test_active_session_without_an_id_counts_as_none(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks(active=[{**ACTIVE_HERE, "id": None}]) as mocks:
        device_id = await _setup(hass, config_entry)
        await _assert_validation_error(
            hass, mocks, "no_charging_session", device_id=device_id
        )


async def test_unknown_device_id_is_a_validation_error(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks() as mocks:
        await _setup(hass, config_entry)
        await _assert_validation_error(
            hass, mocks, "charger_not_found", device_id="no-such-device"
        )
    mocks["get_active_transactions"].assert_not_called()


async def test_a_device_from_another_integration_is_a_validation_error(
    hass: HomeAssistant, config_entry
) -> None:
    other_entry = MockConfigEntry(domain="other")
    other_entry.add_to_hass(hass)
    with _api_mocks() as mocks:
        await _setup(hass, config_entry)
        other = dr.async_get(hass).async_get_or_create(
            config_entry_id=other_entry.entry_id, identifiers={("other", "x")}
        )
        await _assert_validation_error(
            hass, mocks, "charger_not_found", device_id=other.id
        )


async def test_a_charger_whose_entry_is_not_loaded_is_a_validation_error(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks() as mocks:
        device_id = await _setup(hass, config_entry)
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await _assert_validation_error(
            hass, mocks, "charger_not_loaded", device_id=device_id
        )


@pytest.mark.parametrize("mode", ["charge", "discharge"])
async def test_charge_and_discharge_without_a_limit_are_validation_errors(
    hass: HomeAssistant, config_entry, mode
) -> None:
    with _api_mocks() as mocks:
        device_id = await _setup(hass, config_entry)
        await _assert_validation_error(
            hass, mocks, "interrupt_limit_required", placeholders={"mode": mode},
            service=SERVICE_INTERRUPT_CHARGING, device_id=device_id, mode=mode,
        )
    mocks["get_active_transactions"].assert_not_called()


@pytest.mark.parametrize("mode", ["idle", "exportmatch", "loadmatch", "clear"])
async def test_a_limit_on_a_mode_without_one_is_a_validation_error(
    hass: HomeAssistant, config_entry, mode
) -> None:
    with _api_mocks() as mocks:
        device_id = await _setup(hass, config_entry)
        await _assert_validation_error(
            hass, mocks, "interrupt_limit_not_allowed", placeholders={"mode": mode},
            service=SERVICE_INTERRUPT_CHARGING, device_id=device_id, mode=mode, limit=10,
        )


@pytest.mark.parametrize(
    "data",
    [
        {"mode": "boost"},
        {"mode": "charge", "limit": 0},
        {"mode": "charge", "limit": 33},
        {"mode": "charge", "limit": "lots"},
        {},
    ],
    ids=["unknown-mode", "zero-limit", "limit-above-rating", "text-limit", "no-mode"],
)
async def test_interrupt_schema_rejects_bad_mode_and_limit(
    hass: HomeAssistant, config_entry, data
) -> None:
    with _api_mocks() as mocks:
        device_id = await _setup(hass, config_entry)
        with pytest.raises(vol.Invalid):
            await _call(hass, SERVICE_INTERRUPT_CHARGING, device_id=device_id, **data)
    mocks["interrupt_transaction"].assert_not_called()


# -- API failures: HomeAssistantError -------------------------------------------


async def _assert_command_error(hass, translation_key, device_id, **placeholders) -> None:
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, SERVICE_PAUSE_CHARGING, device_id=device_id)
    assert not isinstance(err.value, ServiceValidationError)
    assert_translated(err.value, translation_key, **placeholders)


async def test_a_refused_command_is_a_home_assistant_error_and_no_refresh(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks(pause_transaction={"return_value": False}):
        device_id = await _setup(hass, config_entry)
        coordinator = config_entry.runtime_data.coordinator
        with patch.object(coordinator, "async_request_refresh", AsyncMock()) as refresh:
            await _assert_command_error(
                hass, "charging_command_refused", device_id, service=SERVICE_PAUSE_CHARGING
            )
    refresh.assert_not_awaited()


async def test_api_failure_finding_the_session_is_a_home_assistant_error(
    hass: HomeAssistant, config_entry
) -> None:
    failing = {"side_effect": IndraApiError("HTTP 500")}
    with _api_mocks(get_active_transactions=failing):
        device_id = await _setup(hass, config_entry)
        await _assert_command_error(hass, "charging_command_api_error", device_id)


async def test_malformed_session_id_from_the_api_is_a_home_assistant_error(
    hass: HomeAssistant, config_entry
) -> None:
    rejected = {"side_effect": ValueError("badly formed hexadecimal UUID string")}
    with _api_mocks(pause_transaction=rejected):
        device_id = await _setup(hass, config_entry)
        await _assert_command_error(hass, "charging_command_api_error", device_id)


async def test_expired_login_starts_reauth_and_is_a_home_assistant_error(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks(pause_transaction={"side_effect": IndraAuthError("401")}):
        device_id = await _setup(hass, config_entry)
        await _assert_command_error(hass, "charging_command_auth_failed", device_id)
        await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_a_rejected_token_is_refreshed_and_the_command_sent_again(
    hass: HomeAssistant, config_entry
) -> None:
    """A 401 the coordinator would recover from must not make the user log in."""
    rejected_once = {"side_effect": [IndraAuthError("401"), True]}
    with _api_mocks(pause_transaction=rejected_once) as mocks:
        device_id = await _setup(hass, config_entry)
        await _call(hass, SERVICE_PAUSE_CHARGING, device_id=device_id)
        await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert (mocks["pause_transaction"].call_count, flows) == (2, [])


async def test_a_refused_token_refresh_starts_reauth_without_resending(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks(
        pause_transaction={"side_effect": IndraAuthError("401")},
        refresh_token={"return_value": False},
    ) as mocks:
        device_id = await _setup(hass, config_entry)
        await _assert_command_error(hass, "charging_command_auth_failed", device_id)
        await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert (mocks["pause_transaction"].call_count, len(flows)) == (1, 1)


async def test_a_lapsed_login_while_finding_the_session_starts_reauth(
    hass: HomeAssistant, config_entry
) -> None:
    with _api_mocks(
        get_active_transactions={"side_effect": IndraAuthError("401")},
        refresh_token={"return_value": False},
    ) as mocks:
        device_id = await _setup(hass, config_entry)
        await _assert_command_error(hass, "charging_command_auth_failed", device_id)
        await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert ([flow["context"]["source"] for flow in flows], mocks["pause_transaction"].called) == (
        ["reauth"],
        False,
    )
