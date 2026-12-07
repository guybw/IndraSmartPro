"""Charging sessions read from Indra's history, with a local cache.

A session record comes from GET /api/reports/transactions/{id}. Indra
lists the sessions started in a month by their local start date, so
finding the sessions for a range of days means reading that month's index
and then each session. Finished sessions never change, so they are kept in
a Home Assistant Store and not fetched again.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import IndraApi

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "indra_sessions"
STORAGE_VERSION = 1

# A session's figures can still be revised shortly after it ends; after
# this long they are treated as final and cached for good.
SESSION_FINAL_AFTER = timedelta(days=1)

# The index lists sessions by Indra's local date, which can differ from
# Home Assistant's by up to a day near midnight; look this far either side.
INDEX_DATE_MARGIN = timedelta(days=1)


def _require(condition: bool, message: str) -> None:
    """Raise ValueError with ``message`` unless ``condition`` holds."""
    if not condition:
        raise ValueError(message)


def _as_mapping(value: Any, what: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{what} is not an object")
    return value


def _as_number(value: Any, what: str) -> float:
    # bool is an int subclass, but True is never a meaningful energy figure.
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{what} is not a number")
    return value


def _as_time(value: Any, what: str) -> datetime:
    """Parse an API timestamp into an aware UTC datetime."""
    parsed = dt_util.parse_datetime(value) if isinstance(value, str) else None
    if parsed is None:
        raise ValueError(f"{what} is not a timestamp")
    if parsed.tzinfo is None:
        raise ValueError(f"{what} has no time zone")
    return parsed.astimezone(UTC)


def _as_optional_time(value: Any, what: str) -> datetime | None:
    return None if value is None else _as_time(value, what)


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


@dataclass(frozen=True)
class SubTotal:
    """One tariff band's share of a session (e.g. 'Standard', 'Solar')."""

    name: str
    energy_kwh: float
    energy_imported_kwh: float
    energy_exported_kwh: float
    range_miles: float

    @classmethod
    def from_api(cls, raw: Any) -> SubTotal:
        """Read a subTotals entry; raise ValueError if it is malformed."""
        raw = _as_mapping(raw, "subTotal")
        name = raw.get("name")
        _require(isinstance(name, str), "subTotal name is not a string")
        return cls(name, *_energy_figures(raw, "subTotal"))

    def as_dict(self) -> dict[str, Any]:
        """JSON-safe form for service responses."""
        return {
            "name": self.name,
            "energy_kwh": self.energy_kwh,
            "energy_imported_kwh": self.energy_imported_kwh,
            "energy_exported_kwh": self.energy_exported_kwh,
            "range_miles": self.range_miles,
        }


def _energy_figures(raw: dict[str, Any], what: str) -> tuple[float, ...]:
    """energyKwh, energyImportedKwh, energyExportedKwh and rangeMiles, in order."""
    return tuple(
        _as_number(raw.get(key), f"{what} {key}")
        for key in ("energyKwh", "energyImportedKwh", "energyExportedKwh", "rangeMiles")
    )


def _charge_owner(raw: Any) -> str | None:
    if raw is None:
        return None
    name = _as_mapping(raw, "chargeOwner").get("name")
    _require(name is None or isinstance(name, str), "chargeOwner name is not a string")
    return name


def _events(raw: Any) -> tuple[tuple[datetime, datetime | None], ...]:
    """Event times only: Indra's event titles are placeholder text."""
    _require(isinstance(raw, list), "events is not a list")
    return tuple(
        (
            _as_time(_as_mapping(event, "event").get("start"), "event start"),
            _as_optional_time(event.get("end"), "event end"),
        )
        for event in raw
    )


def _sub_totals(raw: Any) -> tuple[SubTotal, ...]:
    _require(isinstance(raw, list), "subTotals is not a list")
    return tuple(SubTotal.from_api(entry) for entry in raw)


@dataclass(frozen=True)
class ChargingSession:
    """One charging session, as Indra reports it once it has been recorded."""

    id: str
    device_uid: str | None
    start: datetime
    end: datetime | None
    energy_kwh: float
    energy_imported_kwh: float
    energy_exported_kwh: float
    range_miles: float
    charge_owner: str | None
    sub_totals: tuple[SubTotal, ...]
    events: tuple[tuple[datetime, datetime | None], ...]

    @classmethod
    def from_api(cls, raw: Any) -> ChargingSession:
        """Read a transaction record; raise ValueError if it is malformed."""
        raw = _as_mapping(raw, "session")
        session_id = raw.get("id")
        _require(isinstance(session_id, str) and session_id != "", "session has no id")
        device_uid = raw.get("deviceUId")
        _require(device_uid is None or isinstance(device_uid, str), "deviceUId is not a string")
        energy, imported, exported, range_miles = _energy_figures(
            _as_mapping(raw.get("totals"), "totals"), "totals"
        )
        return cls(
            id=session_id,
            device_uid=device_uid,
            start=_as_time(raw.get("start"), "start"),
            end=_as_optional_time(raw.get("end"), "end"),
            energy_kwh=energy,
            energy_imported_kwh=imported,
            energy_exported_kwh=exported,
            range_miles=range_miles,
            charge_owner=_charge_owner(raw.get("chargeOwner")),
            sub_totals=_sub_totals(raw.get("subTotals", [])),
            events=_events(raw.get("events", [])),
        )

    def is_final(self, now: datetime) -> bool:
        """Whether the session ended long enough ago that it will not change."""
        return self.end is not None and now - self.end > SESSION_FINAL_AFTER

    def local_start_date(self) -> date:
        """The day the session started in Home Assistant's time zone."""
        return dt_util.as_local(self.start).date()

    def as_dict(self) -> dict[str, Any]:
        """JSON-safe form for service responses (times as ISO 8601 strings)."""
        return {
            "id": self.id,
            "device_uid": self.device_uid,
            "start": _iso(self.start),
            "end": _iso(self.end),
            "energy_kwh": self.energy_kwh,
            "energy_imported_kwh": self.energy_imported_kwh,
            "energy_exported_kwh": self.energy_exported_kwh,
            "range_miles": self.range_miles,
            "charge_owner": self.charge_owner,
            "sub_totals": [sub.as_dict() for sub in self.sub_totals],
            "events": [{"start": _iso(s), "end": _iso(e)} for s, e in self.events],
        }


def _months_between(first: date, last: date) -> Iterable[tuple[int, int]]:
    """Every (year, month) from ``first``'s month to ``last``'s, inclusive."""
    year, month = first.year, first.month
    while (year, month) <= (last.year, last.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _index_date(entry: dict[str, Any]) -> date | None:
    """The local start date an index entry gives, or None if unreadable."""
    value = entry.get("localStartDate")
    parsed = dt_util.parse_datetime(value) if isinstance(value, str) else None
    return parsed.date() if parsed else None


class SessionHistory:
    """Finds charging sessions by date, caching the ones that are finished."""

    def __init__(
        self, hass: HomeAssistant, api: IndraApi, store: Store[dict[str, Any]]
    ) -> None:
        """Use ``api`` to fetch sessions and ``store`` to keep finished ones."""
        self._hass = hass
        self._api = api
        self._store = store
        self._cache: dict[str, ChargingSession] = {}
        self._is_cache_loaded = False
        # The API records behind the cache. Storing these rather than our
        # own form keeps one parser, and keeps fields we do not read yet.
        self._records: dict[str, dict[str, Any]] = {}

    async def async_get_sessions(self, start: date, end: date) -> list[ChargingSession]:
        """Sessions whose local start date is within [start, end], by start time.

        Raises ValueError for a backwards range or a malformed record, and
        lets IndraApiError / IndraAuthError from the API propagate.
        """
        if start > end:
            raise ValueError("start date is after end date")
        cache = await self._async_load_cache()
        cached_before = len(cache)
        sessions: dict[str, ChargingSession] = {}
        for session_id in await self._async_candidate_ids(start, end):
            session = cache.get(session_id) or await self._async_fetch(session_id)
            if session is not None and start <= session.local_start_date() <= end:
                sessions[session.id] = session
        if len(cache) != cached_before:
            await self._store.async_save({"sessions": self._records})
        return sorted(sessions.values(), key=lambda session: session.start)

    async def _async_candidate_ids(self, start: date, end: date) -> list[str]:
        """Ids of indexed sessions that may have started within the range."""
        first, last = start - INDEX_DATE_MARGIN, end + INDEX_DATE_MARGIN
        ids: dict[str, None] = {}
        for year, month in _months_between(first, last):
            index = await self._api.get_transaction_index(year, month)
            for entry in index:
                entry = _as_mapping(entry, "index entry")
                session_id = entry.get("id")
                if not isinstance(session_id, str):
                    raise ValueError("index entry has no id")
                listed = _index_date(entry)
                if listed is None or first <= listed <= last:
                    ids[session_id] = None
        return list(ids)

    async def _async_fetch(self, session_id: str) -> ChargingSession | None:
        """Fetch one session, caching it if it is final."""
        raw = await self._api.get_transaction(session_id)
        if raw is None:
            _LOGGER.debug("Session %s is listed but has no record; skipping", session_id)
            return None
        try:
            session = ChargingSession.from_api(raw)
        except ValueError:
            # A charge in progress can lack its totals until it ends; one such
            # record must not hide every finished session in the range.
            if isinstance(raw, Mapping) and raw.get("end") is None:
                _LOGGER.debug("Session %s is still in progress and unreadable; skipping", session_id)
                return None
            raise
        if session.is_final(dt_util.utcnow()):
            self._cache[session.id] = session
            self._records[session.id] = raw
        return session

    async def _async_load_cache(self) -> dict[str, ChargingSession]:
        """Read cached sessions once; an unreadable entry is dropped and refetched."""
        if not self._is_cache_loaded:
            stored = await self._store.async_load() or {}
            self._is_cache_loaded = True
            for session_id, raw in stored.get("sessions", {}).items():
                try:
                    self._cache[session_id] = ChargingSession.from_api(raw)
                except ValueError:
                    _LOGGER.debug("Cached session %s is unreadable; refetching", session_id)
                    continue
                self._records[session_id] = raw
        return self._cache
