"""Indra's daily and monthly energy reports, with a local cache of past days.

The reports are account-wide and count energy on the day it was delivered,
unlike the session history, which files a session whole under the day it
started. GET /api/reports/daily/{y}/{m}/{d} keeps history for years, so an
import can read hundreds of days; days that can no longer change are kept
in a Home Assistant Store and not fetched again.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import IndraApi

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "indra_daily_reports"
STORAGE_VERSION = 1

# A recent day's report can still grow: a session may not have finished,
# or Indra may not have filed it yet. Days older than this are final.
REPORT_FINAL_AFTER = timedelta(days=2)
# A day with no report may still get one if a charger uploads late, so its
# absence is only final after this long. A judgement, not a measurement: it
# bounds a re-import's refetches to about this many days.
REPORT_MISSING_FINAL_AFTER = timedelta(days=30)


def report_energy_kwh(raw: Any) -> float | None:
    """The totals.energyKwh of a daily or monthly report, or None if missing.

    Indra sends the figure as a number or a numeric string. Anything else
    raises ValueError, so a broken report is never read as no energy.
    """
    if raw is None:
        return None
    totals = raw.get("totals") if isinstance(raw, dict) else None
    if not isinstance(totals, dict):
        raise ValueError("report has no totals")
    value = totals.get("energyKwh")
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ValueError("report energyKwh is not a number")
    energy = float(value)
    if not math.isfinite(energy) or energy < 0:
        raise ValueError("report energyKwh is not a usable amount")
    return energy


def _days(first: date, last: date) -> Iterator[date]:
    day = first
    while day <= last:
        yield day
        day += timedelta(days=1)


def _is_final(day: date, energy: float | None, today: date) -> bool:
    """Whether ``day``'s report, or its absence, can no longer change."""
    settles_after = REPORT_FINAL_AFTER if energy is not None else REPORT_MISSING_FINAL_AFTER
    return day < today - settles_after


def _cached_value(value: Any) -> bool:
    """Whether a stored day holds something this version wrote."""
    return value is None or (isinstance(value, int | float) and not isinstance(value, bool))


class EnergyReports:
    """Reads report energy, caching days that are final."""

    def __init__(self, hass: HomeAssistant, api: IndraApi, store: Store) -> None:
        """Use ``api`` to fetch reports and ``store`` to keep final days."""
        self._hass = hass
        self._api = api
        self._store = store
        self._days: dict[str, float | None] | None = None

    async def async_daily_energy(
        self, first: date, last: date
    ) -> dict[date, float | None]:
        """Report energy for every day in [first, last]; None where Indra has none.

        Lets IndraApiError from the API and ValueError from a malformed
        report propagate. Days read before a failure stay cached.
        """
        cache = await self._async_load()
        today = dt_util.now().date()
        energy: dict[date, float | None] = {}
        fetched_final = False
        try:
            for day in _days(first, last):
                key = day.isoformat()
                if key in cache:
                    energy[day] = cache[key]
                    continue
                energy[day] = await self._async_fetch_day(day)
                if _is_final(day, energy[day], today):
                    cache[key] = energy[day]
                    fetched_final = True
        finally:
            if fetched_final:
                await self._store.async_save({"days": cache})
        return energy

    async def async_monthly_energy(self, month_start: date) -> float | None:
        """Report energy for the month starting ``month_start``."""
        raw = await self._hass.async_add_executor_job(
            self._api.get_monthly_report, month_start.year, month_start.month
        )
        return report_energy_kwh(raw)

    async def _async_fetch_day(self, day: date) -> float | None:
        raw = await self._hass.async_add_executor_job(self._api.get_daily_report, day)
        return report_energy_kwh(raw)

    async def _async_load(self) -> dict[str, float | None]:
        """Read cached days once; an unreadable one is dropped and refetched."""
        if self._days is None:
            stored = await self._store.async_load() or {}
            days = stored.get("days", {})
            self._days = {key: value for key, value in days.items() if _cached_value(value)}
            if len(self._days) != len(days):
                _LOGGER.debug("Dropped %d unreadable cached reports", len(days) - len(self._days))
        return self._days
