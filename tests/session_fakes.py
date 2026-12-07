"""The real session fixture, served the way Indra's history endpoints serve it."""

import json
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import fixtures

FIXTURE = Path(__file__).parent / "fixtures" / "sessions.jsonl"
LONDON = ZoneInfo("Europe/London")


def load_records(device_uid: str = fixtures.DEVICE_UID) -> list[dict]:
    """All 197 fixture sessions, reassigned to ``device_uid``.

    The fixture's own device uid is anonymised and matches no scenario, so
    tests move the sessions onto the scenario's charger.
    """
    records = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    return [{**record, "deviceUId": device_uid} for record in records]


def local_start(record: dict) -> datetime:
    """When a record's session started, in London time."""
    return datetime.fromisoformat(record["start"]).astimezone(LONDON)


def started_between(records: list[dict], first: date, last: date) -> list[dict]:
    """Records whose London start date is within [first, last]."""
    return [r for r in records if first <= local_start(r).date() <= last]


def expected_kwh_by_owner(records: list[dict]) -> dict[str, float]:
    """Each charge owner's share of ``records``, rounded as the integration rounds."""
    totals: dict[str, float] = defaultdict(float)
    for record in records:
        totals[record["chargeOwner"]["name"]] += record["totals"]["energyKwh"]
    return {owner: round(kwh, 2) for owner, kwh in totals.items()}


class FakeIndex:
    """Answers get_transaction_index and get_transaction from records.

    The index lists each session under the London month it started in, with
    a zone-less local date, as Indra's does.
    """

    def __init__(self, records: list[dict]) -> None:
        self.records = {record["id"]: record for record in records}

    def index(self, year: int, month: int, vehicle_uid: str | None = None) -> list[dict]:
        listed = []
        for record in self.records.values():
            start = local_start(record)
            if (start.year, start.month) == (year, month):
                local = start.replace(tzinfo=None).isoformat(timespec="seconds")
                listed.append({"id": record["id"], "localStartDate": local})
        return listed

    def transaction(self, session_id: str) -> dict | None:
        return self.records.get(session_id)

    def overrides(self) -> dict:
        """mock_api keyword arguments that serve these records."""
        return {
            "get_transaction_index": {"side_effect": self.index},
            "get_transaction": {"side_effect": self.transaction},
        }


def utc(*args: int) -> datetime:
    """A UTC datetime, for freezing the clock."""
    return datetime(*args, tzinfo=UTC)
