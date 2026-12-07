"""Tests for the charging-session model and the cached session history."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from custom_components.indra.api import IndraApi, IndraApiError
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


def test_from_api_gives_utc_times_whatever_the_host_time_zone(
    host_in_a_half_hour_zone,
) -> None:
    session = ChargingSession.from_api(
        _record(_uid(1), "2026-02-01T22:47:12Z", "2026-02-02T06:00:00+01:00")
    )

    assert (session.start.utcoffset(), session.end.utcoffset()) == (
        timedelta(0),
        timedelta(0),
    )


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


MALFORMED = {
    "not-a-dict": ("not a record", "session is not an object"),
    "no-id": (_without("id"), "session has no id"),
    "no-start": (_without("start"), "start is not a timestamp"),
    "no-totals": (_without("totals"), "totals is not an object"),
    "empty-id": (_with(id=""), "session has no id"),
    "device-not-a-string": (_with(deviceUId=5), "deviceUId is not a string"),
    "start-not-a-time": (_with(start="yesterday"), "start is not a timestamp"),
    "start-without-zone": (_with(start="2026-02-01T22:00:00"), "start has no time zone"),
    "end-not-a-string": (_with(end=12), "end is not a timestamp"),
    "energy-as-string": (_with(totals={"energyKwh": "7.5"}), "totals energyKwh is not a number"),
    "energy-as-bool": (
        _with(totals={"energyKwh": True, "energyImportedKwh": 1, "energyExportedKwh": 0, "rangeMiles": 0}),
        "totals energyKwh is not a number",
    ),
    "subtotals-not-a-list": (_with(subTotals={"name": "Standard"}), "subTotals is not a list"),
    "subtotal-not-a-dict": (_with(subTotals=["Standard"]), "subTotal is not an object"),
    "subtotal-name-not-a-string": (_with(subTotals=[{"name": 3}]), "subTotal name is not a string"),
    "subtotal-figure-missing": (
        _with(subTotals=[{"name": "Standard", "energyKwh": 1}]),
        "subTotal energyImportedKwh is not a number",
    ),
    "owner-not-a-dict": (_with(chargeOwner="Octopus"), "chargeOwner is not an object"),
    "owner-name-not-a-string": (_with(chargeOwner={"name": 5}), "chargeOwner name is not a string"),
    "events-not-a-list": (_with(events={}), "events is not a list"),
    "event-not-a-dict": (_with(events=["charging"]), "event is not an object"),
    "event-start-missing": (_with(events=[{"end": None}]), "event start is not a timestamp"),
    "event-end-not-a-time": (
        _with(events=[{"start": "2026-02-01T23:30:00Z", "end": "soon"}]),
        "event end is not a timestamp",
    ),
}


@pytest.mark.parametrize(("raw", "message"), MALFORMED.values(), ids=MALFORMED.keys())
def test_from_api_refuses_malformed_records_naming_the_bad_field(raw, message) -> None:
    with pytest.raises(ValueError) as err:
        ChargingSession.from_api(raw)

    assert str(err.value) == message


def test_a_record_without_sub_totals_or_events_has_none() -> None:
    raw = _without("subTotals")
    del raw["events"]

    session = ChargingSession.from_api(raw)

    assert (session.sub_totals, session.events) == ((), ())


def test_a_session_in_progress_has_no_end_in_its_dict() -> None:
    session = ChargingSession.from_api(_record(_uid(1), "2026-12-06T10:00:00Z", None))

    assert session.as_dict()["end"] is None


def test_a_session_is_final_only_once_strictly_past_the_settling_time() -> None:
    session = ChargingSession.from_api(_record(_uid(1), "2026-12-01T10:00:00Z", "2026-12-01T11:00:00Z"))
    settled = session.end + SESSION_FINAL_AFTER

    assert (session.is_final(settled), session.is_final(settled + timedelta(seconds=1))) == (
        False,
        True,
    )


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


def _client() -> MagicMock:
    """A stand-in IndraApi whose async methods are awaitable mocks."""
    return MagicMock(spec=IndraApi)


def _api(fake: FakeIndex) -> MagicMock:
    api = _client()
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
    api = _client()
    api.get_transaction_index.side_effect = IndraApiError("timed out")

    with pytest.raises(IndraApiError):
        await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 28))


async def test_a_backwards_range_is_refused(london) -> None:
    with pytest.raises(ValueError, match="^start date is after end date$"):
        await _history(london, _client()).async_get_sessions(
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



async def test_a_range_across_new_year_reads_both_years_indexes(london) -> None:
    api = _api(FakeIndex([]))

    await _history(london, api).async_get_sessions(date(2025, 12, 31), date(2026, 1, 1))

    months = [call.args for call in api.get_transaction_index.call_args_list]
    assert months == [(2025, 12), (2026, 1)]


async def test_an_index_entry_that_is_not_an_object_is_refused(london) -> None:
    api = _client()
    api.get_transaction_index.return_value = ["not an entry"]

    with pytest.raises(ValueError, match="^index entry is not an object$"):
        await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 7))


@pytest.mark.parametrize("entry_id", [None, 7], ids=["no-id", "numeric-id"])
async def test_an_index_entry_without_a_text_id_is_refused(london, entry_id) -> None:
    api = _client()
    api.get_transaction_index.return_value = [
        {"id": entry_id, "localStartDate": "2026-02-03T20:00:00"}
    ]

    with pytest.raises(ValueError, match="^index entry has no id$"):
        await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 7))
    api.get_transaction.assert_not_called()


@pytest.mark.parametrize("listed", [None, "garbage"], ids=["no-date", "unreadable-date"])
async def test_an_index_entry_without_a_readable_date_is_still_fetched(london, listed) -> None:
    record = _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")
    api = _api(FakeIndex([record]))
    api.get_transaction_index.side_effect = lambda y, m: [{"id": _uid(1), "localStartDate": listed}]

    sessions = await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 7))

    assert [s.id for s in sessions] == [_uid(1)]


async def test_an_index_entry_on_the_last_margin_day_is_fetched(london) -> None:
    """Indra may list a late-evening session under the next day."""
    record = _record(_uid(1), "2026-02-07T23:30:00Z", "2026-02-08T06:00:00Z")
    api = _api(FakeIndex([record]))
    listed = {"id": _uid(1), "localStartDate": "2026-02-08T00:30:00"}
    api.get_transaction_index.side_effect = lambda y, m: [listed]

    sessions = await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 7))

    assert [s.id for s in sessions] == [_uid(1)]


async def test_a_finished_session_is_fetched_once_by_the_same_history(london) -> None:
    records = [_record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")]
    api = _api(FakeIndex(records))
    history = _history(london, api)

    for _ in range(2):
        await history.async_get_sessions(date(2026, 2, 1), date(2026, 2, 28))

    assert api.get_transaction.call_count == 1


async def test_the_cache_is_not_rewritten_when_nothing_new_was_cached(london) -> None:
    record = _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")
    store = MagicMock()
    store.async_load = AsyncMock(return_value={"sessions": {_uid(1): record}})
    store.async_save = AsyncMock()

    await SessionHistory(london, _api(FakeIndex([record])), store).async_get_sessions(
        date(2026, 2, 1), date(2026, 2, 28)
    )

    store.async_save.assert_not_awaited()


async def test_cached_records_survive_an_unreadable_neighbour_and_a_new_save(
    london, hass_storage
) -> None:
    cached = _record(_uid(2), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")
    new = _record(_uid(3), "2026-02-05T20:00:00Z", "2026-02-06T06:00:00Z")
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION,
        "minor_version": 1,
        "key": STORAGE_KEY,
        "data": {"sessions": {_uid(1): {"id": _uid(1)}, _uid(2): cached}},
    }
    api = _api(FakeIndex([cached, new]))

    await _history(london, api).async_get_sessions(date(2026, 2, 1), date(2026, 2, 28))

    fetched = [call.args[0] for call in api.get_transaction.call_args_list]
    saved = hass_storage[STORAGE_KEY]["data"]["sessions"]
    assert (fetched, saved) == ([_uid(3)], {_uid(2): cached, _uid(3): new})


async def test_an_unreadable_session_still_in_progress_is_skipped(london) -> None:
    """A charge in progress may not have its totals yet; it must not hide the rest."""
    finished = _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")
    charging = _record(_uid(2), "2026-02-05T20:00:00Z", "2026-02-06T06:00:00Z")
    charging["end"] = None
    charging["totals"] = None

    sessions = await _history(london, _api(FakeIndex([finished, charging]))).async_get_sessions(
        date(2026, 2, 1), date(2026, 2, 28)
    )

    assert [session.id for session in sessions] == [_uid(1)]


async def test_an_unreadable_finished_session_is_still_refused(london) -> None:
    broken = _record(_uid(1), "2026-02-03T20:00:00Z", "2026-02-04T06:00:00Z")
    broken["totals"] = None

    with pytest.raises(ValueError):
        await _history(london, _api(FakeIndex([broken]))).async_get_sessions(
            date(2026, 2, 1), date(2026, 2, 28)
        )
