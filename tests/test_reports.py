"""Tests for reading Indra's daily and monthly energy reports."""

from datetime import date, timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from custom_components.indra.api import IndraApi, IndraApiError
from custom_components.indra.reports import (
    REPORT_MISSING_FINAL_AFTER,
    STORAGE_KEY,
    STORAGE_VERSION,
    EnergyReports,
    report_energy_kwh,
)

from .conftest import mock_api, offline_session
from .session_fakes import utc

NOW = utc(2026, 12, 6, 12, 0)


def _report(energy) -> dict:
    return {"date": "2026-02-03", "totals": {"energyKwh": energy}, "subtotals": []}


@pytest.mark.parametrize(("energy", "expected"), [(51.51, 51.51), ("7.2", 7.2), (0, 0.0)])
def test_report_energy_is_read_from_its_totals(energy, expected) -> None:
    assert report_energy_kwh(_report(energy)) == expected


def test_a_missing_report_has_no_energy() -> None:
    assert report_energy_kwh(None) is None


@pytest.mark.parametrize(
    "raw",
    [
        "report",
        {"totals": None},
        _report(None),
        _report(True),
        _report("lots"),
        _report(-1),
        _report(float("nan")),
    ],
    ids=["not-a-dict", "no-totals", "null", "bool", "text", "negative", "nan"],
)
def test_a_malformed_report_is_refused(raw) -> None:
    with pytest.raises(ValueError):
        report_energy_kwh(raw)


@pytest.fixture
async def frozen(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> HomeAssistant:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)
    return hass


def _reports(hass: HomeAssistant) -> EnergyReports:
    api = IndraApi(offline_session(), "x@example.invalid", jwt_token="t")
    return EnergyReports(hass, api, Store(hass, STORAGE_VERSION, STORAGE_KEY))


def _daily(day: date) -> dict | None:
    return None if day.day == 2 else _report(day.day)


async def test_daily_energy_is_given_for_every_day_in_the_range(frozen) -> None:
    with mock_api(get_daily_report={"side_effect": _daily}):
        energy = await _reports(frozen).async_daily_energy(
            date(2026, 12, 1), date(2026, 12, 3)
        )

    assert energy == {date(2026, 12, 1): 1, date(2026, 12, 2): None, date(2026, 12, 3): 3}


async def test_days_older_than_two_days_are_not_fetched_again(frozen) -> None:
    with mock_api(get_daily_report={"side_effect": _daily}) as mocks:
        await _reports(frozen).async_daily_energy(date(2026, 11, 30), date(2026, 12, 5))
        mocks["get_daily_report"].reset_mock()
        # A fresh reader, as after a restart: the cache is in the Store.
        energy = await _reports(frozen).async_daily_energy(
            date(2026, 11, 30), date(2026, 12, 5)
        )

    fetched = [call.args[0] for call in mocks["get_daily_report"].call_args_list]
    # 2 December has no report yet, so it is asked for again; see below.
    assert (fetched, energy[date(2026, 12, 2)], energy[date(2026, 12, 3)]) == (
        [date(2026, 12, 2), date(2026, 12, 4), date(2026, 12, 5)],
        None,
        3,
    )


async def _fetches_on_a_second_read(hass: HomeAssistant, day: date) -> int:
    with mock_api(get_daily_report={"return_value": None}) as mocks:
        await _reports(hass).async_daily_energy(day, day)
        mocks["get_daily_report"].reset_mock()
        await _reports(hass).async_daily_energy(day, day)
    return mocks["get_daily_report"].call_count


async def test_a_recently_missing_report_is_asked_for_again(frozen) -> None:
    """A charger that uploads late can still get its day's report filed."""
    recent = NOW.date() - REPORT_MISSING_FINAL_AFTER + timedelta(days=1)

    assert await _fetches_on_a_second_read(frozen, recent) == 1


async def test_a_long_missing_report_is_not_asked_for_again(frozen) -> None:
    old = NOW.date() - REPORT_MISSING_FINAL_AFTER - timedelta(days=1)

    assert await _fetches_on_a_second_read(frozen, old) == 0


async def test_days_read_before_a_failure_are_kept(frozen) -> None:
    def failing_on_the_third(day: date) -> dict:
        if day == date(2026, 11, 3):
            raise IndraApiError("timed out")
        return _report(1)

    with mock_api(get_daily_report={"side_effect": failing_on_the_third}) as mocks:
        with pytest.raises(IndraApiError):
            await _reports(frozen).async_daily_energy(date(2026, 11, 1), date(2026, 11, 4))
        mocks["get_daily_report"].side_effect = _daily
        mocks["get_daily_report"].reset_mock()
        await _reports(frozen).async_daily_energy(date(2026, 11, 1), date(2026, 11, 4))

    fetched = [call.args[0] for call in mocks["get_daily_report"].call_args_list]
    assert fetched == [date(2026, 11, 3), date(2026, 11, 4)]


async def test_an_unreadable_cache_entry_is_fetched_again(frozen, hass_storage) -> None:
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "key": STORAGE_KEY,
        "data": {"days": {"2026-11-01": "garbage", "2026-11-02": 4.5}},
    }
    with mock_api(get_daily_report={"return_value": _report(9)}) as mocks:
        energy = await _reports(frozen).async_daily_energy(
            date(2026, 11, 1), date(2026, 11, 2)
        )

    assert (energy, mocks["get_daily_report"].call_count) == (
        {date(2026, 11, 1): 9, date(2026, 11, 2): 4.5},
        1,
    )


async def test_an_empty_range_fetches_nothing(frozen) -> None:
    with mock_api() as mocks:
        energy = await _reports(frozen).async_daily_energy(
            date(2026, 12, 6), date(2026, 12, 5)
        )

    assert (energy, mocks["get_daily_report"].call_count) == ({}, 0)


async def test_monthly_energy_comes_from_the_monthly_report(frozen) -> None:
    monthly = {"yearMonth": "2026-02", "totals": {"energyKwh": 411.49}}
    with mock_api(get_monthly_report={"return_value": monthly}) as mocks:
        energy = await _reports(frozen).async_monthly_energy(date(2026, 2, 1))

    assert (energy, mocks["get_monthly_report"].call_args.args) == (411.49, (2026, 2))
