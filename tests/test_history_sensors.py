"""Tests for the monthly energy sensors fed by the charging-session history."""

from datetime import date

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.indra.api import IndraApiError
from custom_components.indra.history_coordinator import (
    HISTORY_SCAN_INTERVAL,
    IndraHistoryCoordinator,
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
THIS_MONTH = "sensor.indra_smart_pro_energy_this_month"
LAST_MONTH = "sensor.indra_smart_pro_energy_last_month"
MARCH = (date(2026, 3, 1), date(2026, 3, 31))
FEBRUARY = (date(2026, 2, 1), date(2026, 2, 28))
# The fixture holds sessions later in March than NOW; they have not started yet.
MARCH_SO_FAR = (date(2026, 3, 1), NOW.date())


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
    with mock_api(**FakeIndex(records).overrides()) as mocks:
        yield mocks


@pytest.fixture
async def loaded(london, config_entry, api):
    config_entry.add_to_hass(london)
    assert await london.config_entries.async_setup(config_entry.entry_id)
    await london.async_block_till_done()
    return config_entry


def _kwh(records: list[dict]) -> float:
    return round(sum(r["totals"]["energyKwh"] for r in records), 2)


async def test_energy_this_month_is_the_sum_of_sessions_started_this_month(
    london, loaded, records
) -> None:
    march = started_between(records, *MARCH_SO_FAR)

    state = london.states.get(THIS_MONTH)

    assert float(state.state) == pytest.approx(_kwh(march))


async def test_energy_last_month_is_the_sum_of_sessions_started_last_month(
    london, loaded, records
) -> None:
    february = started_between(records, *FEBRUARY)

    state = london.states.get(LAST_MONTH)

    assert float(state.state) == pytest.approx(_kwh(february))


async def test_monthly_sensors_report_session_count_and_kwh_by_charge_owner(
    london, loaded, records
) -> None:
    february = started_between(records, *FEBRUARY)

    attributes = london.states.get(LAST_MONTH).attributes

    assert {
        "session_count": attributes["session_count"],
        "energy_kwh_by_charge_owner": attributes["energy_kwh_by_charge_owner"],
    } == {
        "session_count": len(february),
        "energy_kwh_by_charge_owner": expected_kwh_by_owner(february),
    }


async def test_energy_this_month_resets_at_the_start_of_the_local_month(
    london, loaded
) -> None:
    attributes = london.states.get(THIS_MONTH).attributes

    assert (attributes["state_class"], attributes["last_reset"]) == (
        "total",
        dt_util.start_of_local_day(date(2026, 3, 1)).isoformat(),
    )


async def test_energy_last_month_is_not_a_long_term_statistic(london, loaded) -> None:
    attributes = london.states.get(LAST_MONTH).attributes

    assert "state_class" not in attributes and "last_reset" not in attributes


async def test_monthly_sensors_are_energy_in_kwh(london, loaded) -> None:
    for entity_id in (THIS_MONTH, LAST_MONTH):
        attributes = london.states.get(entity_id).attributes
        assert (attributes["device_class"], attributes["unit_of_measurement"]) == (
            "energy",
            "kWh",
        )


async def test_monthly_sensors_have_stable_unique_ids(london, loaded) -> None:
    registry = er.async_get(london)

    unique_ids = {
        registry.async_get(entity_id).unique_id for entity_id in (THIS_MONTH, LAST_MONTH)
    }

    assert unique_ids == {
        f"{fixtures.DEVICE_UID}_energy_this_month",
        f"{fixtures.DEVICE_UID}_energy_last_month",
    }


async def test_monthly_sensors_show_two_decimal_places(london, loaded) -> None:
    registry = er.async_get(london)

    options = registry.async_get(THIS_MONTH).options

    assert options["sensor"]["suggested_display_precision"] == 2


async def test_sessions_on_another_charger_are_not_counted(london, config_entry) -> None:
    records = load_records(device_uid="3f1c2a9e-0000-4000-8000-00000000d002")
    with mock_api(**FakeIndex(records).overrides()):
        config_entry.add_to_hass(london)
        assert await london.config_entries.async_setup(config_entry.entry_id)
        await london.async_block_till_done()

        state = london.states.get(LAST_MONTH)

    assert (float(state.state), state.attributes["session_count"]) == (0, 0)


async def test_history_is_kept_in_runtime_data(london, loaded) -> None:
    assert isinstance(loaded.runtime_data.history_coordinator, IndraHistoryCoordinator)


async def test_history_is_polled_on_its_own_slow_interval(
    london, loaded, api, freezer: FrozenDateTimeFactory
) -> None:
    api["get_transaction_index"].reset_mock()

    freezer.tick(HISTORY_SCAN_INTERVAL)
    async_fire_time_changed(london)
    await london.async_block_till_done()

    assert api["get_transaction_index"].call_count > 0


async def test_monthly_sensors_go_unavailable_when_history_fails(
    london, loaded, api, freezer: FrozenDateTimeFactory
) -> None:
    api["get_transaction_index"].side_effect = IndraApiError("timed out")

    freezer.tick(HISTORY_SCAN_INTERVAL)
    async_fire_time_changed(london)
    await london.async_block_till_done()

    assert london.states.get(THIS_MONTH).state == STATE_UNAVAILABLE


async def test_a_malformed_history_record_makes_the_sensors_unavailable(
    london, config_entry, records
) -> None:
    fake = FakeIndex(records)
    broken = started_between(records, *MARCH_SO_FAR)[0]
    fake.records[broken["id"]] = {**broken, "totals": "garbled"}
    with mock_api(**fake.overrides()):
        config_entry.add_to_hass(london)
        assert await london.config_entries.async_setup(config_entry.entry_id)
        await london.async_block_till_done()

        state = london.states.get(THIS_MONTH)

    assert state.state == STATE_UNAVAILABLE


async def test_a_failed_history_does_not_stop_the_charger_loading(
    london, config_entry
) -> None:
    with mock_api(get_transaction_index={"side_effect": IndraApiError("timed out")}):
        config_entry.add_to_hass(london)
        assert await london.config_entries.async_setup(config_entry.entry_id)
        await london.async_block_till_done()

        voltage = london.states.get("sensor.indra_smart_pro_voltage")

    assert voltage.state != STATE_UNAVAILABLE


async def test_months_roll_over_at_local_midnight(
    london, loaded, records, freezer: FrozenDateTimeFactory
) -> None:
    # 1 April 00:30 BST is 31 March 23:30 UTC.
    freezer.move_to(utc(2026, 3, 31, 23, 30))
    async_fire_time_changed(london)
    await london.async_block_till_done()
    await loaded.runtime_data.history_coordinator.async_refresh()
    await london.async_block_till_done()

    state = london.states.get(LAST_MONTH)

    assert float(state.state) == pytest.approx(_kwh(started_between(records, *MARCH)))


# -- Indra's monthly report -----------------------------------------------------------

REPORT_THIS_MONTH = "sensor.indra_smart_pro_report_energy_this_month"
REPORT_LAST_MONTH = "sensor.indra_smart_pro_report_energy_last_month"
REPORTED_KWH = {(2026, 3): 120.5, (2026, 2): 411.49}


def _monthly_report(year: int, month: int, reported=REPORTED_KWH) -> dict:
    return {"yearMonth": f"{year}-{month:02d}", "totals": {"energyKwh": reported[year, month]}}


@pytest.fixture
async def reported(london, config_entry, records):
    with mock_api(
        **FakeIndex(records).overrides(),
        get_monthly_report={"side_effect": _monthly_report},
    ) as mocks:
        config_entry.add_to_hass(london)
        assert await london.config_entries.async_setup(config_entry.entry_id)
        await london.async_block_till_done()
        yield mocks


async def _refresh_history(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(HISTORY_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_report_energy_sensors_show_indras_monthly_report(london, reported) -> None:
    assert (
        float(london.states.get(REPORT_THIS_MONTH).state),
        float(london.states.get(REPORT_LAST_MONTH).state),
    ) == (120.5, 411.49)


async def test_report_energy_sensors_say_they_count_by_delivery_day(
    london, reported
) -> None:
    attributes = london.states.get(REPORT_LAST_MONTH).attributes

    assert attributes["counts_energy_by"] == "delivery_day"


async def test_report_energy_this_month_resets_at_the_start_of_the_local_month(
    london, reported
) -> None:
    attributes = london.states.get(REPORT_THIS_MONTH).attributes

    assert (attributes["state_class"], attributes["last_reset"]) == (
        "total",
        dt_util.start_of_local_day(date(2026, 3, 1)).isoformat(),
    )


async def test_a_missing_monthly_report_shows_as_unknown(london, loaded) -> None:
    assert london.states.get(REPORT_THIS_MONTH).state == STATE_UNKNOWN


async def test_report_energy_is_refreshed_with_the_history(
    london, reported, freezer: FrozenDateTimeFactory
) -> None:
    later = {**REPORTED_KWH, (2026, 3): 130.0}
    reported["get_monthly_report"].side_effect = lambda y, m: _monthly_report(y, m, later)

    await _refresh_history(london, freezer)

    assert float(london.states.get(REPORT_THIS_MONTH).state) == 130.0


async def test_report_energy_sensors_have_stable_unique_ids(london, reported) -> None:
    registry = er.async_get(london)

    unique_ids = {
        registry.async_get(entity_id).unique_id
        for entity_id in (REPORT_THIS_MONTH, REPORT_LAST_MONTH)
    }

    assert unique_ids == {
        f"{fixtures.DEVICE_UID}_report_energy_this_month",
        f"{fixtures.DEVICE_UID}_report_energy_last_month",
    }


SECOND_CHARGER = {**fixtures.DEVICES[0], "deviceUID": "11111111-2222-4333-8444-666666666666"}


@pytest.mark.parametrize(
    ("devices", "expected"),
    [
        ([*fixtures.DEVICES, SECOND_CHARGER], [f"{fixtures.DEVICE_UID}_report_energy_this_month"]),
        ([SECOND_CHARGER, *fixtures.DEVICES], [f"{fixtures.DEVICE_UID}_report_energy_this_month"]),
        ([], []),
    ],
    ids=["two-chargers", "two-chargers-listed-the-other-way", "no-chargers"],
)
async def test_the_account_wide_report_is_shown_once_whatever_order_indra_lists_chargers(
    london, config_entry, records, devices, expected
) -> None:
    with mock_api(**FakeIndex(records).overrides(), get_devices={"return_value": devices}):
        config_entry.add_to_hass(london)
        assert await london.config_entries.async_setup(config_entry.entry_id)
        await london.async_block_till_done()

    unique_ids = [
        entry.unique_id
        for entry in er.async_entries_for_config_entry(er.async_get(london), config_entry.entry_id)
        if entry.unique_id.endswith("_report_energy_this_month")
    ]
    assert unique_ids == expected


async def test_a_malformed_monthly_report_makes_the_sensors_unavailable(
    london, reported, freezer: FrozenDateTimeFactory
) -> None:
    reported["get_monthly_report"].side_effect = lambda y, m: {"totals": "garbled"}

    await _refresh_history(london, freezer)

    assert london.states.get(REPORT_THIS_MONTH).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    "failure",
    [IndraApiError("timed out"), lambda y, m: {"totals": "garbled"}],
    ids=["api-error", "malformed"],
)
async def test_a_failed_monthly_report_leaves_the_session_sensors_available(
    london, reported, records, freezer: FrozenDateTimeFactory, failure
) -> None:
    """The report is an extra: it must not take the session totals down with it."""
    reported["get_monthly_report"].side_effect = failure

    await _refresh_history(london, freezer)

    assert (
        float(london.states.get(THIS_MONTH).state),
        london.states.get(REPORT_THIS_MONTH).state,
        london.states.get(REPORT_LAST_MONTH).state,
    ) == (
        pytest.approx(_kwh(started_between(records, *MARCH_SO_FAR))),
        STATE_UNAVAILABLE,
        STATE_UNAVAILABLE,
    )
