"""Tests for importing charging sessions into long-term statistics."""

import json
import math
from functools import partial
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    get_metadata,
    statistics_during_period,
)
from homeassistant.components.recorder.util import get_instance
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.indra.api import IndraApiError, IndraAuthError
from custom_components.indra.const import DOMAIN
from custom_components.indra.sessions import ChargingSession
from custom_components.indra.statistics import (
    EARLIEST_START_DATE,
    MAX_IMPORT_MONTHS,
    SERVICE_IMPORT_STATISTICS,
    STATISTIC_NAME,
    async_register_statistics_services,
    cumulative_rows,
    default_start_date,
    hourly_energy,
    scale_to_daily_reports,
    statistic_id_for,
)

from . import fixtures
from .conftest import mock_api
from .errors import assert_translated

FIXTURE = Path(__file__).parent / "fixtures" / "sessions.jsonl"
RECORDS = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
DEVICE_UID = "3f1c2a9e-0000-4000-8000-00000000d001"
STATISTIC_ID = f"{DOMAIN}:charging_energy_3f1c2a9e_0000_4000_8000_00000000d001"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _record(session_id: str, start: str, end: str | None, kwh: float = 7.5) -> dict:
    """An API session record shaped like the real ones."""
    totals = {
        "costInclTax": 0,
        "energyExportedKwh": 0,
        "energyImportedKwh": kwh,
        "energyKwh": kwh,
        "rangeMiles": 20.5,
    }
    return {
        "id": session_id,
        "deviceUId": DEVICE_UID,
        "start": start,
        "end": end,
        "chargeOwner": {"id": 2, "name": "Octopus"},
        "totals": totals,
        "subTotals": [{"name": "Standard", **totals}],
        "events": [],
    }


def _uid(n: int) -> str:
    return f"3f1c2a9e-0000-4000-8000-{n:012d}"


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


class FakeHistoryApi:
    """Answers the index, transaction and telemetry calls from records."""

    def __init__(
        self,
        records: list[dict],
        telemetry: dict | None = None,
        daily_kwh: dict[date, float] | None = None,
    ) -> None:
        self.records = {r["id"]: r for r in records}
        self.telemetry = telemetry or {}
        self.daily_kwh = daily_kwh or {}

    def daily_report(self, day: date) -> dict | None:
        if day not in self.daily_kwh:
            return None
        return {"date": day.isoformat(), "totals": {"energyKwh": self.daily_kwh[day]}}

    def index(self, year: int, month: int) -> list[dict]:
        listed = []
        for record in self.records.values():
            start = _utc(record["start"])
            if (start.year, start.month) == (year, month):
                local = start.replace(tzinfo=None).isoformat(timespec="seconds")
                listed.append({"id": record["id"], "localStartDate": local})
        return listed

    def overrides(self, **extra) -> dict:
        """Keyword arguments for mock_api."""
        return {
            "get_transaction_index": {"side_effect": self.index},
            "get_transaction": {"side_effect": self.records.get},
            "get_transaction_telemetry": {
                "side_effect": lambda session_id: self.telemetry.get(session_id, [])
            },
            "get_daily_report": {"side_effect": self.daily_report},
            **extra,
        }


# -- pure helpers ----------------------------------------------------------------


def test_statistic_id_is_per_device_with_underscores() -> None:
    assert statistic_id_for(DEVICE_UID) == STATISTIC_ID


def test_session_energy_goes_into_the_utc_hour_it_started() -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:47:12.5Z", "2026-02-02T06:00:00Z", kwh=9.25)
    )

    assert hourly_energy(session, []) == {datetime(2026, 2, 1, 22, tzinfo=UTC): 9.25}


def test_session_energy_goes_into_the_utc_hour_whatever_the_host_time_zone(
    host_in_a_half_hour_zone,
) -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:47:12.5Z", "2026-02-02T06:00:00Z", kwh=9.25)
    )

    assert hourly_energy(session, []) == {datetime(2026, 2, 1, 22, tzinfo=UTC): 9.25}


def test_a_session_lasting_months_is_not_spread_over_its_duration() -> None:
    """One real session ran for 5308 h; its energy stays in its start hour."""
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-04-27T18:05:00Z", "2026-12-04T14:00:00Z", kwh=39.95)
    )

    assert hourly_energy(session, []) == {datetime(2026, 4, 27, 18, tzinfo=UTC): 39.95}


def test_telemetry_spreads_energy_in_proportion_to_power_per_hour() -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:30:00Z", "2026-02-02T01:00:00Z", kwh=12)
    )
    samples = [
        {"time": "2026-02-01T22:30:00Z", "powerKw": 3, "tariffRateType": 0},
        {"time": "2026-02-01T23:00:00Z", "powerKw": "6.0", "tariffRateType": 0},
        {"time": "2026-02-01T23:30:00Z", "powerKw": 3, "tariffRateType": 0},
        {"time": "2026-02-02T00:15:00Z", "powerKw": 0, "tariffRateType": 0},
    ]

    assert hourly_energy(session, samples) == {
        datetime(2026, 2, 1, 22, tzinfo=UTC): 3.0,
        datetime(2026, 2, 1, 23, tzinfo=UTC): 9.0,
    }


@pytest.mark.parametrize(
    "samples",
    [
        [{"time": "2026-02-01T23:00:00Z", "powerKw": 0}],
        [{"time": "later", "powerKw": 5}],
        [{"time": "2026-02-01T23:00:00Z", "powerKw": "lots"}],
        [{"time": "2026-02-01T23:00:00Z", "powerKw": -2}],
        [{"time": "2026-02-01T23:00:00Z", "powerKw": True}],
        [{"time": "2026-02-01T23:00:00", "powerKw": 4}],
        ["not a sample"],
    ],
    ids=["zero", "bad-time", "bad-power", "negative", "bool", "no-zone", "not-a-dict"],
)
def test_unusable_telemetry_falls_back_to_the_start_hour(samples) -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:30:00Z", "2026-02-02T01:00:00Z", kwh=4)
    )

    assert hourly_energy(session, samples) == {datetime(2026, 2, 1, 22, tzinfo=UTC): 4}


def test_hours_are_utc_whatever_zone_the_session_started_in() -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:47:00+05:30", "2026-02-02T06:00:00Z", kwh=2)
    )

    assert [hour.tzinfo for hour in hourly_energy(session, [])] == [UTC]


def test_a_sample_whose_time_is_not_text_is_ignored() -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:30:00Z", "2026-02-02T01:00:00Z", kwh=4)
    )
    samples = [{"time": 1769986800, "powerKw": 5}]

    assert hourly_energy(session, samples) == {datetime(2026, 2, 1, 22, tzinfo=UTC): 4}


def test_telemetry_below_one_kilowatt_still_spreads_the_energy() -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:30:00Z", "2026-02-02T01:00:00Z", kwh=4)
    )
    samples = [{"time": "2026-02-01T23:10:00Z", "powerKw": 0.5}]

    assert hourly_energy(session, samples) == {datetime(2026, 2, 1, 23, tzinfo=UTC): 4}


def test_cumulative_rows_continue_from_the_previous_sum_in_hour_order() -> None:
    late, early = datetime(2026, 2, 2, 1, tzinfo=UTC), datetime(2026, 2, 1, 22, tzinfo=UTC)

    rows = cumulative_rows({late: 2.0, early: 1.5}, starting_sum=10.0)

    assert rows == [
        {"start": early, "state": 11.5, "sum": 11.5},
        {"start": late, "state": 13.5, "sum": 13.5},
    ]


def test_every_charger_on_a_reported_day_is_scaled_by_the_same_factor() -> None:
    """The report is account-wide, so chargers keep their shares of the day."""
    first, second = datetime(2026, 12, 1, 9, tzinfo=UTC), datetime(2026, 12, 1, 18, tzinfo=UTC)
    energy = {"a": {first: 1.0}, "b": {second: 3.0}}

    scaled = scale_to_daily_reports(energy, {date(2026, 12, 1): 8.0}, charger_uid=None)

    assert scaled == {"a": {first: 2.0}, "b": {second: 6.0}}


def test_report_only_days_are_left_out_without_a_single_charger() -> None:
    assert scale_to_daily_reports({}, {date(2026, 12, 1): 8.0}, charger_uid=None) == {}


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2026, 12, 6), EARLIEST_START_DATE),
        (date(2028, 6, 15), date(2025, 7, 1)),
    ],
)
def test_default_start_date_looks_back_at_most_max_import_months(today, expected) -> None:
    assert MAX_IMPORT_MONTHS == 36
    assert default_start_date(today) == expected


# -- the import_statistics action -------------------------------------------------


@pytest.fixture
def mock_recorder_before_hass(async_test_recorder) -> None:
    """Prepare the recorder before hass starts, as recorder_mock requires."""


@pytest.fixture
async def london(
    recorder_mock: Recorder, hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> HomeAssistant:
    """Home Assistant with a recorder, in the charger's time zone, on NOW."""
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)
    return hass


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _import(hass: HomeAssistant, **data) -> None:
    await hass.services.async_call(
        DOMAIN, SERVICE_IMPORT_STATISTICS, data, blocking=True
    )
    await async_wait_recording_done(hass)


async def _rows(hass: HomeAssistant, statistic_id: str = STATISTIC_ID) -> list[dict]:
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        EPOCH,
        None,
        {statistic_id},
        "hour",
        None,
        {"sum", "state"},
    )
    return result.get(statistic_id, [])


def _finished_energy(records: list[dict]) -> float:
    return math.fsum(r["totals"]["energyKwh"] for r in records if r["end"] is not None)


async def test_import_totals_every_finished_real_session(london, config_entry) -> None:
    api = FakeHistoryApi(RECORDS)
    with mock_api(**api.overrides()):
        await _setup(london, config_entry)
        await _import(london)

    rows = await _rows(london)

    assert rows[-1]["sum"] == pytest.approx(_finished_energy(RECORDS))


async def test_import_creates_an_external_energy_statistic(london, config_entry) -> None:
    api = FakeHistoryApi(RECORDS[:3])
    with mock_api(**api.overrides()):
        await _setup(london, config_entry)
        await _import(london)

    metadata = await get_instance(london).async_add_executor_job(
        partial(get_metadata, london, statistic_ids={STATISTIC_ID})
    )

    assert metadata[STATISTIC_ID][1] == {
        "has_mean": False,
        "mean_type": StatisticMeanType.NONE,
        "has_sum": True,
        "name": STATISTIC_NAME,
        "source": DOMAIN,
        "statistic_id": STATISTIC_ID,
        "unit_class": "energy",
        "unit_of_measurement": "kWh",
    }


async def test_running_the_import_again_writes_identical_rows(london, config_entry) -> None:
    api = FakeHistoryApi(RECORDS)
    with mock_api(**api.overrides()):
        await _setup(london, config_entry)
        await _import(london)
        first = await _rows(london)
        await _import(london)
        second = await _rows(london)

    assert second == first


async def test_a_later_start_date_continues_the_sum_without_double_counting(
    london, config_entry
) -> None:
    api = FakeHistoryApi(RECORDS)
    with mock_api(**api.overrides()):
        await _setup(london, config_entry)
        await _import(london)
        full = await _rows(london)
        await _import(london, start_date="2026-01-01")
        partial = await _rows(london)

    assert partial == full


async def test_unfinished_sessions_are_left_for_the_next_import(
    london, config_entry
) -> None:
    records = [
        _record(_uid(1), "2026-12-01T20:00:00Z", "2026-12-02T06:00:00Z", kwh=10),
        _record(_uid(2), "2026-12-06T09:00:00Z", None, kwh=3),
    ]
    with mock_api(**FakeHistoryApi(records).overrides()):
        await _setup(london, config_entry)
        await _import(london)

    assert [(row["start"], row["sum"]) for row in await _rows(london)] == [
        (datetime(2026, 12, 1, 20, tzinfo=UTC).timestamp(), 10)
    ]


async def test_telemetry_weights_the_imported_hours(london, config_entry) -> None:
    records = [_record(_uid(1), "2026-12-01T20:10:00Z", "2026-12-01T22:00:00Z", kwh=6)]
    telemetry = {
        _uid(1): [
            {"time": "2026-12-01T20:30:00Z", "powerKw": 1, "tariffRateType": 0},
            {"time": "2026-12-01T21:30:00Z", "powerKw": 2, "tariffRateType": 0},
        ]
    }
    with mock_api(**FakeHistoryApi(records, telemetry).overrides()):
        await _setup(london, config_entry)
        await _import(london)

    assert [(row["start"], row["sum"]) for row in await _rows(london)] == [
        (datetime(2026, 12, 1, 20, tzinfo=UTC).timestamp(), pytest.approx(2)),
        (datetime(2026, 12, 1, 21, tzinfo=UTC).timestamp(), pytest.approx(6)),
    ]


def _hours_and_sums(rows: list[dict]) -> list[tuple[datetime, float]]:
    return [
        (datetime.fromtimestamp(row["start"], UTC), pytest.approx(row["sum"]))
        for row in rows
    ]


async def _full_then_from(
    hass: HomeAssistant, entry: MockConfigEntry, api: FakeHistoryApi, start: str
) -> tuple[list[dict], list[dict]]:
    """Rows after a default import, then after re-importing from ``start``."""
    with mock_api(**api.overrides()):
        await _setup(hass, entry)
        await _import(hass)
        full = await _rows(hass)
        await _import(hass, start_date=start)
        return full, await _rows(hass)


async def test_a_later_start_keeps_energy_an_earlier_session_drew_inside_the_window(
    london, config_entry
) -> None:
    """A session started before the window still owns the hours it drew inside it."""
    records = [
        _record(_uid(1), "2026-11-30T23:30:00Z", "2026-12-01T02:00:00Z", kwh=4),
        _record(_uid(2), "2026-12-01T20:00:00Z", "2026-12-01T22:00:00Z", kwh=5),
    ]
    telemetry = {
        _uid(1): [
            {"time": "2026-11-30T23:45:00Z", "powerKw": 2},
            {"time": "2026-12-01T00:30:00Z", "powerKw": 2},
        ]
    }

    full, partial = await _full_then_from(
        london, config_entry, FakeHistoryApi(records, telemetry), "2026-12-01"
    )

    assert _hours_and_sums(partial) == _hours_and_sums(full)


async def test_a_later_start_matches_a_full_import_when_telemetry_reaches_back(
    london, config_entry
) -> None:
    """Energy drawn before the window was counted before it; never count it twice."""
    records = [_record(_uid(1), "2026-12-01T00:10:00Z", "2026-12-01T02:00:00Z", kwh=4)]
    telemetry = {
        _uid(1): [
            {"time": "2026-11-30T23:30:00Z", "powerKw": 2},
            {"time": "2026-12-01T00:30:00Z", "powerKw": 2},
        ]
    }

    full, partial = await _full_then_from(
        london, config_entry, FakeHistoryApi(records, telemetry), "2026-12-01"
    )

    assert _hours_and_sums(partial) == _hours_and_sums(full)


async def test_an_import_writes_nothing_before_its_window(london, config_entry) -> None:
    """Only the share drawn from the first day on is imported."""
    records = [_record(_uid(1), "2026-12-01T00:10:00Z", "2026-12-01T02:00:00Z", kwh=4)]
    telemetry = {
        _uid(1): [
            {"time": "2026-11-30T23:30:00Z", "powerKw": 2},
            {"time": "2026-12-01T00:30:00Z", "powerKw": 2},
        ]
    }
    with mock_api(**FakeHistoryApi(records, telemetry).overrides()):
        await _setup(london, config_entry)
        await _import(london, start_date="2026-12-01")

    assert _hours_and_sums(await _rows(london)) == [
        (datetime(2026, 12, 1, 0, tzinfo=UTC), pytest.approx(2))
    ]


async def test_hours_that_lost_their_energy_are_rewritten_on_reimport(
    london, config_entry
) -> None:
    """Telemetry that arrives later moves energy out of the start hour."""
    records = [_record(_uid(1), "2026-12-01T18:05:00Z", "2026-12-02T06:00:00Z", kwh=6)]
    api = FakeHistoryApi(records)
    with mock_api(**api.overrides()):
        await _setup(london, config_entry)
        await _import(london)
        api.telemetry = {_uid(1): [{"time": "2026-12-02T00:30:00Z", "powerKw": 3}]}
        await _import(london)

    assert _hours_and_sums(await _rows(london)) == [
        (datetime(2026, 12, 1, 18, tzinfo=UTC), pytest.approx(0)),
        (datetime(2026, 12, 2, 0, tzinfo=UTC), pytest.approx(6)),
    ]


async def test_a_later_start_continues_from_a_previous_sum_of_zero(
    london, config_entry
) -> None:
    """A rewritten hour can hold a sum of 0, which is a sum, not a missing one."""
    records = [_record(_uid(1), "2026-12-01T18:05:00Z", "2026-12-02T06:00:00Z", kwh=6)]
    api = FakeHistoryApi(records)
    with mock_api(**api.overrides()):
        await _setup(london, config_entry)
        await _import(london)
        api.telemetry = {_uid(1): [{"time": "2026-12-02T00:30:00Z", "powerKw": 3}]}
        await _import(london)
        await _import(london, start_date="2026-12-02")

    assert _hours_and_sums(await _rows(london)) == [
        (datetime(2026, 12, 1, 18, tzinfo=UTC), pytest.approx(0)),
        (datetime(2026, 12, 2, 0, tzinfo=UTC), pytest.approx(6)),
    ]


async def test_sessions_starting_in_the_same_hour_add_up(london, config_entry) -> None:
    records = [
        _record(_uid(1), "2026-12-01T20:05:00Z", "2026-12-01T20:20:00Z", kwh=2),
        _record(_uid(2), "2026-12-01T20:40:00Z", "2026-12-01T21:30:00Z", kwh=3),
    ]
    with mock_api(**FakeHistoryApi(records).overrides()):
        await _setup(london, config_entry)
        await _import(london)

    assert _hours_and_sums(await _rows(london)) == [
        (datetime(2026, 12, 1, 20, tzinfo=UTC), pytest.approx(5))
    ]


async def test_a_session_without_a_device_does_not_stop_later_ones(
    london, config_entry
) -> None:
    orphan = _record(_uid(1), "2026-12-01T18:00:00Z", "2026-12-01T19:00:00Z", kwh=4)
    orphan["deviceUId"] = None
    records = [orphan, _record(_uid(2), "2026-12-01T20:00:00Z", "2026-12-02T06:00:00Z", kwh=5)]
    with mock_api(**FakeHistoryApi(records).overrides()):
        await _setup(london, config_entry)
        await _import(london)

    assert _hours_and_sums(await _rows(london)) == [
        (datetime(2026, 12, 1, 20, tzinfo=UTC), pytest.approx(5))
    ]


async def test_a_start_date_of_today_is_allowed(london, config_entry) -> None:
    records = [_record(_uid(1), "2026-12-06T09:00:00Z", "2026-12-06T10:00:00Z", kwh=3)]
    with mock_api(**FakeHistoryApi(records).overrides()):
        await _setup(london, config_entry)
        await _import(london, start_date="2026-12-06")

    assert [row["sum"] for row in await _rows(london)] == [3]


async def test_the_default_start_reads_the_index_back_to_the_earliest_month(
    london, config_entry
) -> None:
    api = FakeHistoryApi([])
    with mock_api(**api.overrides()) as mocks:
        await _setup(london, config_entry)
        # Setup reads recent months for the monthly sensors; count only the import.
        mocks["get_transaction_index"].reset_mock()
        await _import(london)

    months = [call.args for call in mocks["get_transaction_index"].call_args_list]
    # 2024-01-01 is the floor; sessions from the month before it may still
    # have drawn power inside the window.
    assert (months[0], months[-1]) == ((2023, 11), (2026, 12))
    assert await _rows(london) == []


async def test_a_start_date_in_the_future_is_refused(london, config_entry) -> None:
    with mock_api(**FakeHistoryApi([]).overrides()):
        await _setup(london, config_entry)
        with pytest.raises(ServiceValidationError) as err:
            await _import(london, start_date="2026-12-07")

    assert_translated(err.value, "import_start_in_future")


async def test_an_api_failure_is_reported_as_an_error(london, config_entry) -> None:
    failing = {"side_effect": IndraApiError("timed out")}
    with mock_api(**FakeHistoryApi([]).overrides(get_transaction_index=failing)):
        await _setup(london, config_entry)
        with pytest.raises(HomeAssistantError) as err:
            await _import(london)

    assert_translated(err.value, "statistics_api_error")


async def test_a_telemetry_failure_is_reported_as_an_error(london, config_entry) -> None:
    records = [_record(_uid(1), "2026-12-01T20:00:00Z", "2026-12-02T06:00:00Z")]
    failing = {"side_effect": IndraApiError("timed out")}
    with mock_api(
        **FakeHistoryApi(records).overrides(get_transaction_telemetry=failing)
    ):
        await _setup(london, config_entry)
        with pytest.raises(HomeAssistantError) as err:
            await _import(london)

    assert_translated(err.value, "statistics_api_error")


async def test_a_malformed_session_is_reported_as_an_error(london, config_entry) -> None:
    broken = _record(_uid(1), "2026-12-01T20:00:00Z", "2026-12-02T06:00:00Z")
    broken["totals"] = "nothing"
    with mock_api(**FakeHistoryApi([broken]).overrides()):
        await _setup(london, config_entry)
        with pytest.raises(HomeAssistantError) as err:
            await _import(london)

    assert_translated(err.value, "statistics_malformed_response")


async def test_an_index_that_is_not_a_list_is_reported_as_malformed(
    london, config_entry
) -> None:
    overrides = FakeHistoryApi([]).overrides()
    overrides["get_transaction_index"] = {"return_value": 5}
    with mock_api(**overrides):
        await _setup(london, config_entry)
        with pytest.raises(HomeAssistantError) as err:
            await _import(london)

    assert_translated(err.value, "statistics_malformed_response")


async def test_sessions_without_a_device_are_not_imported(london, config_entry) -> None:
    orphan = _record(_uid(1), "2026-12-01T20:00:00Z", "2026-12-02T06:00:00Z")
    orphan["deviceUId"] = None
    with mock_api(**FakeHistoryApi([orphan]).overrides()):
        await _setup(london, config_entry)
        await _import(london)

    assert await _rows(london) == []


# -- agreeing with Indra's daily reports -------------------------------------------


async def _import_and_read(
    hass: HomeAssistant, entry: MockConfigEntry, api: FakeHistoryApi, **data
) -> list[tuple[datetime, float]]:
    with mock_api(**api.overrides()):
        await _setup(hass, entry)
        await _import(hass, **data)
    return _hours_and_sums(await _rows(hass))


async def test_a_days_hours_are_scaled_to_its_daily_report(london, config_entry) -> None:
    """The within-day shape stays; the day's total becomes Indra's figure."""
    records = [
        _record(_uid(1), "2026-12-01T20:00:00Z", "2026-12-01T21:00:00Z", kwh=4),
        _record(_uid(2), "2026-12-01T22:00:00Z", "2026-12-01T23:00:00Z", kwh=6),
    ]
    api = FakeHistoryApi(records, daily_kwh={date(2026, 12, 1): 15})

    rows = await _import_and_read(london, config_entry, api, start_date="2026-12-01")

    assert rows == [
        (datetime(2026, 12, 1, 20, tzinfo=UTC), pytest.approx(6)),
        (datetime(2026, 12, 1, 22, tzinfo=UTC), pytest.approx(15)),
    ]


async def test_a_day_without_a_report_keeps_its_session_hours(london, config_entry) -> None:
    records = [
        _record(_uid(1), "2026-12-01T20:00:00Z", "2026-12-01T21:00:00Z", kwh=4),
        _record(_uid(2), "2026-12-02T20:00:00Z", "2026-12-02T21:00:00Z", kwh=6),
    ]
    api = FakeHistoryApi(records, daily_kwh={date(2026, 12, 2): 3})

    rows = await _import_and_read(london, config_entry, api, start_date="2026-12-01")

    assert rows == [
        (datetime(2026, 12, 1, 20, tzinfo=UTC), pytest.approx(4)),
        (datetime(2026, 12, 2, 20, tzinfo=UTC), pytest.approx(7)),
    ]


async def _noon_rows(
    hass: HomeAssistant, entry: MockConfigEntry, day: date, kwh: float
) -> list[tuple[datetime, float]]:
    """Rows on the account's only charger after importing a report-only day."""
    with mock_api(**FakeHistoryApi([], daily_kwh={day: kwh}).overrides()):
        await _setup(hass, entry)
        await _import(hass, start_date=day.isoformat())
    return _hours_and_sums(await _rows(hass, statistic_id_for(fixtures.DEVICE_UID)))


async def test_report_energy_on_a_day_without_sessions_goes_to_local_noon(
    london, config_entry
) -> None:
    """In July, London noon is 11:00 UTC."""
    rows = await _noon_rows(london, config_entry, date(2026, 7, 15), 5.5)

    assert rows == [(datetime(2026, 7, 15, 11, tzinfo=UTC), pytest.approx(5.5))]


async def test_noon_on_the_spring_clock_change_is_still_local_noon(
    london, config_entry
) -> None:
    """29 Mar 2026 starts in GMT and ends in BST; its noon is 11:00 UTC."""
    rows = await _noon_rows(london, config_entry, date(2026, 3, 29), 2)

    assert rows == [(datetime(2026, 3, 29, 11, tzinfo=UTC), pytest.approx(2))]


async def test_days_are_local_days_across_clock_changes(london, config_entry) -> None:
    """25 Oct 2026 has 25 hours in London: 23:00 UTC on the 24th to 00:00 on the 26th."""
    records = [
        # 23:30 BST on the 24th: not part of the 25th's report.
        _record(_uid(1), "2026-10-24T22:30:00Z", "2026-10-24T22:45:00Z", kwh=1),
        # 00:30 BST and 23:30 GMT, both on the 25th.
        _record(_uid(2), "2026-10-24T23:30:00Z", "2026-10-24T23:45:00Z", kwh=2),
        _record(_uid(3), "2026-10-25T23:30:00Z", "2026-10-25T23:45:00Z", kwh=3),
    ]
    api = FakeHistoryApi(records, daily_kwh={date(2026, 10, 25): 10})

    rows = await _import_and_read(london, config_entry, api, start_date="2026-10-24")

    assert rows == [
        (datetime(2026, 10, 24, 22, tzinfo=UTC), pytest.approx(1)),
        (datetime(2026, 10, 24, 23, tzinfo=UTC), pytest.approx(1 + 4)),
        (datetime(2026, 10, 25, 23, tzinfo=UTC), pytest.approx(1 + 4 + 6)),
    ]


async def test_a_later_start_with_reports_matches_a_full_import(
    london, config_entry
) -> None:
    records = [
        _record(_uid(1), "2026-11-30T20:00:00Z", "2026-11-30T21:00:00Z", kwh=4),
        _record(_uid(2), "2026-12-01T20:00:00Z", "2026-12-01T22:00:00Z", kwh=5),
    ]
    reports = {date(2026, 11, 30): 4.5, date(2026, 12, 1): 6, date(2026, 12, 2): 1}

    full, partial = await _full_then_from(
        london, config_entry, FakeHistoryApi(records, daily_kwh=reports), "2026-12-01"
    )

    assert _hours_and_sums(partial) == _hours_and_sums(full)


async def test_a_reimport_fetches_only_the_reports_that_can_still_change(
    london, config_entry
) -> None:
    """Today is 6 Dec: today is never read, and filed days before the 4th are cached."""
    filed = {date(2026, 11, 1) + timedelta(days=n): 1.0 for n in range(36)}
    with mock_api(**FakeHistoryApi([], daily_kwh=filed).overrides()) as mocks:
        await _setup(london, config_entry)
        await _import(london, start_date="2026-11-01")
        mocks["get_daily_report"].reset_mock()
        await _import(london, start_date="2026-11-01")

    fetched = [call.args[0] for call in mocks["get_daily_report"].call_args_list]
    assert fetched == [date(2026, 12, 4), date(2026, 12, 5)]


async def test_a_malformed_daily_report_is_reported_as_an_error(
    london, config_entry
) -> None:
    broken = {"side_effect": lambda day: {"totals": {"energyKwh": "lots"}}}
    with mock_api(**FakeHistoryApi([]).overrides(get_daily_report=broken)):
        await _setup(london, config_entry)
        with pytest.raises(HomeAssistantError) as err:
            await _import(london, start_date="2026-12-01")

    assert err.value.translation_key == "statistics_malformed_response"


# -- choosing the config entry ------------------------------------------------------


async def test_an_entry_can_be_chosen_by_id(london, config_entry) -> None:
    records = [_record(_uid(1), "2026-12-01T20:00:00Z", "2026-12-02T06:00:00Z", kwh=5)]
    with mock_api(**FakeHistoryApi(records).overrides()):
        await _setup(london, config_entry)
        await _import(london, config_entry_id=config_entry.entry_id)

    assert [row["sum"] for row in await _rows(london)] == [5]


async def test_an_unknown_entry_id_is_refused(london, config_entry) -> None:
    with mock_api(**FakeHistoryApi([]).overrides()):
        await _setup(london, config_entry)
        with pytest.raises(ServiceValidationError) as err:
            await _import(london, config_entry_id="no-such-entry")

    assert_translated(err.value, "entry_not_found")


async def test_an_entry_of_another_integration_is_refused(london, config_entry) -> None:
    other = MockConfigEntry(domain="other_integration")
    other.add_to_hass(london)
    with mock_api(**FakeHistoryApi([]).overrides()):
        await _setup(london, config_entry)
        with pytest.raises(ServiceValidationError) as err:
            await _import(london, config_entry_id=other.entry_id)

    assert_translated(err.value, "entry_not_found")


async def test_an_unloaded_entry_is_refused(london, config_entry) -> None:
    with mock_api(**FakeHistoryApi([]).overrides()):
        await _setup(london, config_entry)
        assert await london.config_entries.async_unload(config_entry.entry_id)
        assert config_entry.state is ConfigEntryState.NOT_LOADED
        with pytest.raises(ServiceValidationError) as err:
            await _import(london, config_entry_id=config_entry.entry_id)

    assert_translated(err.value, "entry_not_loaded")


async def test_the_action_needs_a_loaded_entry(london) -> None:
    async_register_statistics_services(london)

    with pytest.raises(ServiceValidationError) as err:
        await _import(london)

    assert_translated(err.value, "no_loaded_entries")


async def test_several_loaded_entries_need_an_entry_id(london, config_entry) -> None:
    second = MockConfigEntry(
        domain=DOMAIN, unique_id="second@example.invalid", data=dict(config_entry.data)
    )
    with mock_api(**FakeHistoryApi([]).overrides()):
        await _setup(london, config_entry)
        second.add_to_hass(london)
        assert await london.config_entries.async_setup(second.entry_id)
        with pytest.raises(ServiceValidationError) as err:
            await _import(london)

    assert_translated(err.value, "multiple_entries")


def test_the_fixture_has_no_session_without_an_end() -> None:
    """The whole-history total above relies on every real session being finished."""
    assert all(record["end"] for record in RECORDS)


def test_the_fixture_holds_one_device() -> None:
    assert {record["deviceUId"] for record in RECORDS} == {DEVICE_UID}


def test_the_statistic_id_is_lowercase_whatever_case_indra_sends() -> None:
    assert statistic_id_for("3F1C2A9E-0000-4000-8000-00000000D001") == (
        "indra:charging_energy_3f1c2a9e_0000_4000_8000_00000000d001"
    )


async def test_a_start_date_before_indras_history_reads_from_the_earliest_date(
    london, config_entry
) -> None:
    """2000-01-01 must not walk 300 empty months of the index."""
    fake = FakeHistoryApi([])
    with mock_api(**fake.overrides()) as mocks:
        await _setup(london, config_entry)
        await _import(london, start_date="2000-01-01")

    months = {call.args[:2] for call in mocks["get_transaction_index"].call_args_list}
    # 2024-01-01, less the 31-day session lookback and the 1-day index margin.
    assert min(months) == (2023, 11)


async def test_a_rejected_token_is_renewed_and_the_import_retried(london, config_entry) -> None:
    fake = FakeHistoryApi([])
    with mock_api(**fake.overrides()):
        await _setup(london, config_entry)
        with (
            patch.object(
                config_entry.runtime_data.history,
                "async_get_sessions",
                side_effect=[IndraAuthError("expired"), []],
            ) as reads,
            patch.object(
                config_entry.runtime_data.coordinator,
                "async_refresh_rejected_token",
                return_value=True,
            ),
        ):
            await _import(london)

    assert reads.await_count == 2


async def test_a_token_indra_will_not_renew_asks_to_log_in_again(london, config_entry) -> None:
    fake = FakeHistoryApi([])
    with mock_api(**fake.overrides()):
        await _setup(london, config_entry)
        with (
            patch.object(
                config_entry.runtime_data.history,
                "async_get_sessions",
                side_effect=IndraAuthError("expired"),
            ),
            patch.object(
                config_entry.runtime_data.coordinator,
                "async_refresh_rejected_token",
                return_value=False,
            ),
            pytest.raises(HomeAssistantError) as err,
        ):
            await _import(london)
        await london.async_block_till_done()

    assert_translated(err.value, "statistics_auth_failed")
    assert len(list(config_entry.async_get_active_flows(london, {SOURCE_REAUTH}))) == 1
