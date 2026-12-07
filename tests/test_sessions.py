"""Tests for the charging-session model and the cached session history."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from custom_components.indra.api import IndraApiError
from custom_components.indra.sessions import (
    SESSION_FINAL_AFTER,
    STORAGE_KEY,
    STORAGE_VERSION,
    ChargingSession,
    SessionHistory,
    SubTotal,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sessions.jsonl"
RECORDS = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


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
        "deviceUId": "3f1c2a9e-0000-4000-8000-00000000d001",
        "start": start,
        "end": end,
        "chargeOwner": {"id": 2, "name": "Octopus"},
        "totals": totals,
        "subTotals": [{"name": "Standard", **totals}],
        "events": [],
    }


def _uid(n: int) -> str:
    return f"3f1c2a9e-0000-4000-8000-{n:012d}"


def _parse_api_time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


# -- ChargingSession.from_api ------------------------------------------------


@pytest.mark.parametrize("raw", RECORDS, ids=[r["id"][:8] for r in RECORDS])
def test_from_api_reads_every_real_session(raw: dict) -> None:
    session = ChargingSession.from_api(raw)

    assert session.as_dict() == {
        "id": raw["id"],
        "device_uid": raw["deviceUId"],
        "start": _parse_api_time(raw["start"]).isoformat(),
        "end": _parse_api_time(raw["end"]).isoformat(),
        "energy_kwh": raw["totals"]["energyKwh"],
        "energy_imported_kwh": raw["totals"]["energyImportedKwh"],
        "energy_exported_kwh": raw["totals"]["energyExportedKwh"],
        "range_miles": raw["totals"]["rangeMiles"],
        "charge_owner": raw["chargeOwner"]["name"],
        "sub_totals": [
            {
                "name": sub["name"],
                "energy_kwh": sub["energyKwh"],
                "energy_imported_kwh": sub["energyImportedKwh"],
                "energy_exported_kwh": sub["energyExportedKwh"],
                "range_miles": sub["rangeMiles"],
            }
            for sub in raw["subTotals"]
        ],
        "events": [
            {
                "start": _parse_api_time(event["start"]).isoformat(),
                "end": _parse_api_time(event["end"]).isoformat(),
            }
            for event in raw["events"]
        ],
    }


def test_from_api_keeps_variable_fractional_seconds_in_utc() -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2024-09-11T19:26:49.367Z", "2024-09-12T07:44:27.72Z")
    )

    assert session.start == datetime(2024, 9, 11, 19, 26, 49, 367000, tzinfo=UTC)
    assert session.end == datetime(2024, 9, 12, 7, 44, 27, 720000, tzinfo=UTC)


def test_from_api_accepts_a_session_still_in_progress() -> None:
    raw = _record(_uid(1), "2026-12-06T10:00:00Z", None)
    raw["chargeOwner"] = None

    session = ChargingSession.from_api(raw)

    assert (session.end, session.charge_owner) == (None, None)


def test_as_dict_is_json_safe_and_leaves_out_placeholder_event_text() -> None:
    raw = _record(_uid(1), "2026-02-01T22:00:00Z", "2026-02-02T06:00:00Z")
    raw["events"] = [
        {
            "start": "2026-02-01T23:30:00Z",
            "end": "2026-02-02T05:30:00Z",
            "title": "TODO: Event title",
            "description": "TODO: Event description",
        }
    ]

    text = json.dumps(ChargingSession.from_api(raw).as_dict())

    assert "TODO" not in text


def test_sub_totals_are_frozen_value_objects() -> None:
    session = ChargingSession.from_api(RECORDS[0])

    assert isinstance(session.sub_totals[0], SubTotal)
    with pytest.raises(AttributeError):
        session.sub_totals[0].energy_kwh = 0  # type: ignore[misc]


def _without(key: str) -> dict:
    raw = _record(_uid(1), "2026-02-01T22:00:00Z", "2026-02-02T06:00:00Z")
    del raw[key]
    return raw


def _with(**changes) -> dict:
    raw = _record(_uid(1), "2026-02-01T22:00:00Z", "2026-02-02T06:00:00Z")
    raw.update(changes)
    return raw


@pytest.mark.parametrize(
    "raw",
    [
        "not a record",
        _without("id"),
        _without("start"),
        _without("totals"),
        _with(id=""),
        _with(start="yesterday"),
        _with(start="2026-02-01T22:00:00"),
        _with(end=12),
        _with(totals={"energyKwh": "7.5"}),
        _with(totals={"energyKwh": True, "energyImportedKwh": 1, "energyExportedKwh": 0, "rangeMiles": 0}),
        _with(subTotals={"name": "Standard"}),
        _with(chargeOwner={"name": 5}),
        _with(events=[{"start": "2026-02-01T23:30:00Z", "end": "soon"}]),
    ],
    ids=[
        "not-a-dict",
        "no-id",
        "no-start",
        "no-totals",
        "empty-id",
        "start-not-a-time",
        "start-without-zone",
        "end-not-a-string",
        "energy-as-string",
        "energy-as-bool",
        "subtotals-not-a-list",
        "owner-name-not-a-string",
        "event-end-not-a-time",
    ],
)
def test_from_api_refuses_malformed_records(raw) -> None:
    with pytest.raises(ValueError):
        ChargingSession.from_api(raw)


# -- SessionHistory ------------------------------------------------------------


class FakeIndex:
    """Answers get_transaction_index from a list of records.

    ``bucket`` decides which month a record is listed under, so a test can
    model an index kept in a different time zone from Home Assistant's.
    """

    def __init__(self, records: list[dict], bucket=lambda start: start) -> None:
        self.records = {r["id"]: r for r in records}
        self.bucket = bucket

    def index(self, year: int, month: int) -> list[dict]:
        listed = []
        for record in self.records.values():
            start = self.bucket(_parse_api_time(record["start"]))
            if (start.year, start.month) == (year, month):
                local = start.replace(tzinfo=None).isoformat(timespec="seconds")
                listed.append({"id": record["id"], "localStartDate": local})
        return listed

    def transaction(self, session_id: str) -> dict | None:
        return self.records.get(session_id)


def _api(fake: FakeIndex) -> MagicMock:
    api = MagicMock()
    api.get_transaction_index.side_effect = fake.index
    api.get_transaction.side_effect = fake.transaction
    return api


def _history(hass: HomeAssistant, api) -> SessionHistory:
    return SessionHistory(hass, api, Store(hass, STORAGE_VERSION, STORAGE_KEY))


@pytest.fixture
async def london(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> HomeAssistant:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to(NOW)
    return hass


async def test_sessions_are_chosen_by_local_start_date_across_bst(london) -> None:
    """00:30 BST on 1 April is 23:30 UTC on 31 March: it belongs to April.

    The index here is kept in UTC, so that session is listed under March;
    the history must still look in the neighbouring month to find it.
    """
    records = [
        _record(_uid(1), "2026-03-31T22:30:00Z", "2026-04-01T05:00:00Z"),  # 31 Mar 23:30 BST
        _record(_uid(2), "2026-03-31T23:30:00Z", "2026-04-01T06:00:00Z"),  # 1 Apr 00:30 BST
        _record(_uid(3), "2026-04-30T22:59:00Z", "2026-05-01T06:00:00Z"),  # 30 Apr 23:59 BST
        _record(_uid(4), "2026-04-30T23:00:00Z", "2026-05-01T07:00:00Z"),  # 1 May 00:00 BST
    ]
    history = _history(london, _api(FakeIndex(records, bucket=lambda start: start)))

    sessions = await history.async_get_sessions(date(2026, 4, 1), date(2026, 4, 30))

    assert [s.id for s in sessions] == [_uid(2), _uid(3)]


async def test_sessions_are_sorted_by_start_and_listed_once(london) -> None:
    records = [
        _record(_uid(2), "2026-02-10T20:00:00Z", "2026-02-11T06:00:00Z"),
        _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z"),
    ]
    fake = FakeIndex(records)
    api = _api(fake)
    api.get_transaction_index.side_effect = lambda y, m: fake.index(y, m) * 2

    sessions = await _history(london, api).async_get_sessions(
        date(2026, 2, 1), date(2026, 2, 28)
    )

    assert [s.id for s in sessions] == [_uid(1), _uid(2)]


async def test_finished_sessions_are_served_from_the_cache(london) -> None:
    records = [_record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")]
    api = _api(FakeIndex(records))
    store = Store(london, STORAGE_VERSION, STORAGE_KEY)
    await SessionHistory(london, api, store).async_get_sessions(
        date(2026, 2, 1), date(2026, 2, 28)
    )
    api.get_transaction.reset_mock()

    # A new history, as after a restart, reads the same store.
    sessions = await SessionHistory(london, api, store).async_get_sessions(
        date(2026, 2, 1), date(2026, 2, 28)
    )

    assert [s.id for s in sessions] == [_uid(1)]
    api.get_transaction.assert_not_called()


@pytest.mark.parametrize(
    "end",
    [None, (NOW - SESSION_FINAL_AFTER + timedelta(minutes=1)).isoformat()],
    ids=["in-progress", "ended-recently"],
)
async def test_unfinished_sessions_are_fetched_every_time(london, end) -> None:
    records = [_record(_uid(1), "2026-12-05T20:00:00Z", end)]
    api = _api(FakeIndex(records))
    history = _history(london, api)

    for _ in range(2):
        await history.async_get_sessions(date(2026, 12, 5), date(2026, 12, 6))

    assert api.get_transaction.call_count == 2


async def test_a_missing_session_is_skipped(london) -> None:
    records = [
        _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z"),
        _record(_uid(2), "2026-02-05T20:00:00Z", "2026-02-06T06:00:00Z"),
    ]
    fake = FakeIndex(records)
    api = _api(fake)
    api.get_transaction.side_effect = lambda sid: None if sid == _uid(1) else fake.transaction(sid)

    sessions = await _history(london, api).async_get_sessions(
        date(2026, 2, 1), date(2026, 2, 28)
    )

    assert [s.id for s in sessions] == [_uid(2)]


async def test_index_entries_far_outside_the_range_are_not_fetched(london) -> None:
    records = [
        _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z"),
        _record(_uid(2), "2026-02-20T20:00:00Z", "2026-02-21T06:00:00Z"),
    ]
    api = _api(FakeIndex(records))

    await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 7))

    fetched = [call.args[0] for call in api.get_transaction.call_args_list]
    assert fetched == [_uid(1)]


async def test_api_errors_propagate(london) -> None:
    api = MagicMock()
    api.get_transaction_index.side_effect = IndraApiError("timed out")

    with pytest.raises(IndraApiError):
        await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 28))


async def test_a_backwards_range_is_refused(london) -> None:
    with pytest.raises(ValueError):
        await _history(london, MagicMock()).async_get_sessions(
            date(2026, 2, 28), date(2026, 2, 1)
        )


async def test_a_corrupt_cache_entry_is_fetched_again(london, hass_storage) -> None:
    record = _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {"sessions": {_uid(1): {"id": _uid(1)}}},
    }
    api = _api(FakeIndex([record]))

    sessions = await _history(london, api).async_get_sessions(
        date(2026, 2, 1), date(2026, 2, 28)
    )

    assert [s.id for s in sessions] == [_uid(1)]
    api.get_transaction.assert_called_once_with(_uid(1))

