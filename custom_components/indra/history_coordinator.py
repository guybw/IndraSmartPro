"""Monthly charging totals, read from Indra's session history.

Totals are summed from the sessions themselves. A session counts towards
the month it started in (Home Assistant's local time), the way the Indra
app files it, and always whole: some sessions run for days or months, so
their energy is never spread over their duration.

The figures from /api/reports/monthly are read alongside and kept apart.
They count energy on the day it was delivered, so they differ from the
session totals whenever a session crosses a month boundary.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IndraApiError
from .const import DOMAIN
from .coordinator import MALFORMED_RESPONSE_ERRORS
from .reports import EnergyReports
from .sessions import ChargingSession, SessionHistory

_LOGGER = logging.getLogger(__name__)

# Past months never change and the current one grows a session at a time,
# so there is no need to poll the history as often as the charger itself.
HISTORY_SCAN_INTERVAL = timedelta(minutes=30)

# Energy figures are reported to the nearest 10 Wh, as Indra reports them.
ENERGY_DECIMALS = 2

# Label for sessions Indra records without a charge owner.
UNKNOWN_CHARGE_OWNER = "unknown"


@dataclass(frozen=True)
class EnergySummary:
    """How many sessions there were and how much energy they delivered."""

    session_count: int = 0
    energy_kwh: float = 0.0
    energy_kwh_by_charge_owner: dict[str, float] = field(default_factory=dict)

    @classmethod
    def of(cls, sessions: Iterable[ChargingSession]) -> EnergySummary:
        """Sum ``sessions``, rounding each total to ENERGY_DECIMALS."""
        count = 0
        total = 0.0
        by_owner: dict[str, float] = defaultdict(float)
        for session in sessions:
            count += 1
            total += session.energy_kwh
            by_owner[session.charge_owner or UNKNOWN_CHARGE_OWNER] += session.energy_kwh
        return cls(
            session_count=count,
            energy_kwh=round(total, ENERGY_DECIMALS),
            energy_kwh_by_charge_owner={
                owner: round(kwh, ENERGY_DECIMALS) for owner, kwh in by_owner.items()
            },
        )


@dataclass(frozen=True)
class MonthlyHistory:
    """The sessions and report energy of the current and previous local month."""

    this_month_start: date
    this_month: tuple[ChargingSession, ...]
    last_month: tuple[ChargingSession, ...]
    # Account-wide kWh from /api/reports/monthly; None where Indra has no report.
    this_month_report_kwh: float | None = None
    last_month_report_kwh: float | None = None
    # False when the reports could not be read; the sessions still were.
    reports_read: bool = True

    def this_month_summary(self, device_uid: str) -> EnergySummary:
        """Totals for one charger's sessions started this month."""
        return EnergySummary.of(_on_device(self.this_month, device_uid))

    def last_month_summary(self, device_uid: str) -> EnergySummary:
        """Totals for one charger's sessions started last month."""
        return EnergySummary.of(_on_device(self.last_month, device_uid))


def _on_device(
    sessions: Iterable[ChargingSession], device_uid: str
) -> Iterable[ChargingSession]:
    return (session for session in sessions if session.device_uid == device_uid)


def month_starts(today: date) -> tuple[date, date]:
    """First days of the previous month and of the month containing ``today``."""
    this_month = today.replace(day=1)
    last_month = (this_month - timedelta(days=1)).replace(day=1)
    return last_month, this_month


class IndraHistoryCoordinator(DataUpdateCoordinator[MonthlyHistory]):
    """Polls the session history for this month and last month."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        history: SessionHistory,
        reports: EnergyReports,
    ) -> None:
        """Read ``history`` and ``reports`` every HISTORY_SCAN_INTERVAL."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_history",
            update_interval=HISTORY_SCAN_INTERVAL,
        )
        self._history = history
        self._reports = reports

    async def _async_update_data(self) -> MonthlyHistory:
        """Fetch last month's and this month's sessions and monthly reports."""
        # Login failures are left to the charger coordinator, which refreshes
        # the token or starts reauth; here they only make the totals stale.
        try:
            return await self._async_read_months(dt_util.now().date())
        except IndraApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="history_poll_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except MALFORMED_RESPONSE_ERRORS as err:
            # Only the type: the message could repeat the record's contents.
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="history_poll_malformed",
                translation_placeholders={"error_type": type(err).__name__},
            ) from err

    async def _async_read_months(self, today: date) -> MonthlyHistory:
        last_month_start, this_month_start = month_starts(today)
        sessions = await self._history.async_get_sessions(last_month_start, today)
        history = MonthlyHistory(
            this_month_start=this_month_start,
            this_month=tuple(s for s in sessions if s.local_start_date() >= this_month_start),
            last_month=tuple(s for s in sessions if s.local_start_date() < this_month_start),
        )
        return await self._async_with_reports(history, last_month_start)

    async def _async_with_reports(
        self, history: MonthlyHistory, last_month_start: date
    ) -> MonthlyHistory:
        """Add the monthly reports to ``history``, or mark them unread.

        The reports are an extra: a failure to read them must not make the
        session totals, which were read without error, unavailable too.
        """
        try:
            this_month = await self._reports.async_monthly_energy(history.this_month_start)
            last_month = await self._reports.async_monthly_energy(last_month_start)
        except (IndraApiError, *MALFORMED_RESPONSE_ERRORS) as err:
            # Only the type: the message could repeat the report's contents.
            _LOGGER.warning("Could not read Indra's monthly reports: %s", type(err).__name__)
            return replace(history, reports_read=False)
        return replace(
            history, this_month_report_kwh=this_month, last_month_report_kwh=last_month
        )
