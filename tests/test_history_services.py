"""Tests for the indra.get_sessions action (charging history by date)."""

import json
from datetime import date
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.indra.api import IndraApiError, IndraAuthError
from custom_components.indra.const import DOMAIN
from custom_components.indra.history_services import (
    MAX_HISTORY_DAYS,
    SERVICE_GET_SESSIONS,
    async_register_history_services,
)

from . import fixtures
from .conftest import mock_api
from .session_fakes import (
    FakeIndex,
    expected_kwh_by_owner,
    load_records,
    started_between,
    utc,
)

NOW = utc(2026, 3, 10, 12, 0)
FEB_1, FEB_28 = date(2026, 2, 1), date(2026, 2, 28)


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> HomeAssistant:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)
    return hass


@pytest.fixture
def records() -> list[dict]:
    return load_records()


@pytest.fixture
def api(records):
    """Mocked API serving the real session fixture."""
    with mock_api(**FakeIndex(records).overrides()) as mocks:
        yield mocks


async def _load(hass: HomeAssistant, entry: MockConfigEntry) -> MockConfigEntry:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
async def loaded(london, config_entry, api) -> MockConfigEntry:
    """One loaded Indra entry; loading the integration registers the action."""
    await _load(london, config_entry)
    return config_entry


def _second_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Indra Charger (second)",
        unique_id="second@example.com",
        data={
            "email": "second@example.com",
            "mobile_key": "00000000-0000-4000-8000-000000000002",
            "jwt_token": "y" * 64,
        },
    )


async def _get_sessions(hass: HomeAssistant, **data) -> dict:
    return await hass.services.async_call(
        DOMAIN, SERVICE_GET_SESSIONS, data, blocking=True, return_response=True
    )


async def test_get_sessions_returns_the_sessions_started_in_the_range(
    london, loaded, records
) -> None:
    expected = started_between(records, FEB_1, FEB_28)

    response = await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    assert [s["id"] for s in response["sessions"]] == [r["id"] for r in expected]


async def test_get_sessions_totals_the_energy_of_the_range(london, loaded, records) -> None:
    expected = started_between(records, FEB_1, FEB_28)

    response = await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    assert {
        "count": response["count"],
        "total_energy_kwh": response["total_energy_kwh"],
        "energy_kwh_by_charge_owner": response["energy_kwh_by_charge_owner"],
    } == {
        "count": len(expected),
        "total_energy_kwh": round(sum(r["totals"]["energyKwh"] for r in expected), 2),
        "energy_kwh_by_charge_owner": expected_kwh_by_owner(expected),
    }


async def test_get_sessions_response_is_json_and_hides_no_secrets(london, loaded) -> None:
    response = await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    text = json.dumps(response)

    assert fixtures.EMAIL not in text and "TODO" not in text


async def test_end_date_is_inclusive(london, loaded, records) -> None:
    day = date(2026, 2, 14)

    response = await _get_sessions(london, start_date=day, end_date=day)

    assert response["count"] == len(started_between(records, day, day)) > 0


async def test_an_end_date_before_the_start_date_is_refused(london, loaded) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await _get_sessions(london, start_date=FEB_28, end_date=FEB_1)

    assert err.value.translation_key == "end_date_before_start_date"


async def test_a_range_longer_than_the_limit_is_refused(london, loaded) -> None:
    start = date(2023, 1, 1)
    end = date.fromordinal(start.toordinal() + MAX_HISTORY_DAYS)

    with pytest.raises(ServiceValidationError) as err:
        await _get_sessions(london, start_date=start, end_date=end)

    assert err.value.translation_key == "history_range_too_long"


async def test_a_range_of_exactly_the_limit_is_allowed(london, loaded, api) -> None:
    start = date(2024, 1, 1)
    end = date.fromordinal(start.toordinal() + MAX_HISTORY_DAYS - 1)

    response = await _get_sessions(london, start_date=start, end_date=end)

    assert response["count"] > 0


async def test_the_entry_must_be_named_when_several_are_loaded(
    london, loaded, api
) -> None:
    await _load(london, _second_entry())

    with pytest.raises(ServiceValidationError) as err:
        await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    assert err.value.translation_key == "multiple_entries"


async def test_a_named_entry_is_used_when_several_are_loaded(
    london, loaded, api, records
) -> None:
    await _load(london, _second_entry())

    response = await _get_sessions(
        london, start_date=FEB_1, end_date=FEB_28, config_entry_id=loaded.entry_id
    )

    assert response["count"] == len(started_between(records, FEB_1, FEB_28))


async def test_an_unknown_entry_is_refused(london, loaded) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await _get_sessions(
            london, start_date=FEB_1, end_date=FEB_28, config_entry_id="no-such-entry"
        )

    assert err.value.translation_key == "entry_not_found"


async def test_an_unloaded_entry_is_refused(london, loaded) -> None:
    assert await london.config_entries.async_unload(loaded.entry_id)

    with pytest.raises(ServiceValidationError) as err:
        await _get_sessions(
            london, start_date=FEB_1, end_date=FEB_28, config_entry_id=loaded.entry_id
        )

    assert err.value.translation_key == "entry_not_loaded"


async def test_an_entry_of_another_integration_is_refused(london, loaded) -> None:
    other = MockConfigEntry(domain="sun")
    other.add_to_hass(london)

    with pytest.raises(ServiceValidationError) as err:
        await _get_sessions(
            london, start_date=FEB_1, end_date=FEB_28, config_entry_id=other.entry_id
        )

    assert err.value.translation_key == "entry_not_found"


async def test_the_action_explains_when_no_charger_is_loaded(london) -> None:
    async_register_history_services(london)

    with pytest.raises(ServiceValidationError) as err:
        await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    assert err.value.translation_key == "no_loaded_entries"


def _history_raises(entry: MockConfigEntry, error: Exception):
    """Make the entry's session history fail with ``error``."""
    return patch.object(entry.runtime_data.history, "async_get_sessions", side_effect=error)


async def test_an_api_failure_is_reported_as_a_home_assistant_error(
    london, loaded
) -> None:
    with (
        _history_raises(loaded, IndraApiError("timed out")),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    assert (type(err.value), err.value.translation_key) == (
        HomeAssistantError,
        "history_unavailable",
    )


async def test_a_malformed_record_is_reported_as_a_home_assistant_error(
    london, loaded
) -> None:
    with (
        _history_raises(loaded, ValueError("bad")),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    assert err.value.translation_key == "history_malformed"


async def test_an_index_that_is_not_a_list_is_reported_as_malformed(
    london, config_entry
) -> None:
    """Valid JSON of the wrong shape fails as a TypeError deep in the reader."""
    with mock_api(get_transaction_index={"return_value": 5}):
        await _load(london, config_entry)
        with pytest.raises(HomeAssistantError) as err:
            await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)

    assert err.value.translation_key == "history_malformed"


async def test_a_rejected_login_asks_the_user_to_log_in_again(london, loaded) -> None:
    with (
        _history_raises(loaded, IndraAuthError("expired")),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _get_sessions(london, start_date=FEB_1, end_date=FEB_28)
    await london.async_block_till_done()

    flows = loaded.async_get_active_flows(london, {SOURCE_REAUTH})
    assert (err.value.translation_key, len(list(flows))) == ("history_auth_failed", 1)


async def test_registering_the_action_needs_no_loaded_entry(hass: HomeAssistant) -> None:
    async_register_history_services(hass)

    assert hass.services.has_service(DOMAIN, SERVICE_GET_SESSIONS)
