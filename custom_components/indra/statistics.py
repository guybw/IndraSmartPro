"""Import charging sessions into Home Assistant's long-term statistics.

Each charger gets one external statistic holding the energy it delivered,
so the Energy dashboard and statistics graphs can show charging history
that happened before (or while) Home Assistant was not polling.

A session's energy is put into the hour it started. Indra's per-session
telemetry, when it has any, spreads the energy over the hours in which
power was drawn instead. It is never spread evenly over the session's
duration: a car can stay plugged in for months (one real session lasted
5308 hours) while charging for an hour or two.

Those hours give each day's shape; Indra's daily report gives its total.
Each local day's hours are scaled so they add up to the energy the daily
report says was delivered that day, which also moves the energy of a
session that ran past midnight onto the days it was drawn.

An import covers the hours from its start date on, whichever session the
energy came from, and rewrites every row in that window. The cumulative
sum continues from the last row before the window, so importing again,
from the same or a later start date, writes the same rows a full import
would.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import Any

import voluptuous as vol
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.helpers.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    StatisticsRow,
    async_add_external_statistics,
    statistics_during_period,
)
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .api import IndraApi, IndraApiError, IndraAuthError
from .command_services import async_run_with_token_refresh
from .const import DOMAIN
from .coordinator import MALFORMED_RESPONSE_ERRORS
from .data import IndraConfigEntry
from .entry_lookup import loaded_indra_entry
from .sessions import ChargingSession

_LOGGER = logging.getLogger(__name__)

SERVICE_IMPORT_STATISTICS = "import_statistics"
ATTR_START_DATE = "start_date"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"

STATISTIC_NAME = "Indra charging energy"
ENERGY_UNIT_CLASS = "energy"

# Indra Smart PRO history does not go back further than this.
EARLIEST_START_DATE = date(2024, 1, 1)
# Without a start date, look back this many calendar months, this one included.
MAX_IMPORT_MONTHS = 36
MONTHS_PER_YEAR = 12

# How long before the import window a session may have started and still
# draw power inside it. No session's telemetry has been seen with data yet,
# so this is a judgement: a car left plugged in across a month boundary.
SESSION_LOOKBACK = timedelta(days=31)
# Where to search from for the last row before the import window.
STATISTICS_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Where a day's report energy goes when no session put any hours on it.
LOCAL_NOON = time(12)

IMPORT_STATISTICS_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_START_DATE): cv.date,
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


def statistic_id_for(device_uid: str) -> str:
    """The external statistic id holding one charger's charging energy."""
    # Statistic ids must be lowercase; Indra may send uids in either case.
    return f"{DOMAIN}:charging_energy_{device_uid.lower().replace('-', '_')}"


def statistic_metadata(device_uid: str) -> StatisticMetaData:
    """Metadata for a charger's cumulative charging-energy statistic."""
    return StatisticMetaData(
        mean_type=StatisticMeanType.NONE,
        has_sum=True,
        name=STATISTIC_NAME,
        source=DOMAIN,
        statistic_id=statistic_id_for(device_uid),
        unit_class=ENERGY_UNIT_CLASS,
        unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
    )


def default_start_date(today: date) -> date:
    """First day of the oldest month an import without a start date covers."""
    months_back = MAX_IMPORT_MONTHS - 1
    month_index = today.year * MONTHS_PER_YEAR + today.month - 1 - months_back
    oldest = date(month_index // MONTHS_PER_YEAR, month_index % MONTHS_PER_YEAR + 1, 1)
    return max(oldest, EARLIEST_START_DATE)


def _floor_to_hour(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def _sample_power(sample: Any) -> tuple[datetime, float] | None:
    """(hour, kW) from one telemetry sample, or None if it is unusable."""
    if not isinstance(sample, Mapping):
        return None
    power = sample.get("powerKw")
    # bool is an int subclass, but True is never a power reading.
    if isinstance(power, bool) or not isinstance(power, int | float | str):
        return None
    try:
        power_kw = float(power)
    except ValueError:
        return None
    time = sample.get("time")
    parsed = dt_util.parse_datetime(time) if isinstance(time, str) else None
    # A sample without a zone cannot be placed in an hour with confidence.
    if parsed is None or parsed.tzinfo is None or not power_kw > 0:
        return None
    return _floor_to_hour(parsed), power_kw


def _power_by_hour(samples: Iterable[Any]) -> dict[datetime, float]:
    """Total sampled kW per UTC hour, ignoring unusable samples."""
    power: dict[datetime, float] = defaultdict(float)
    for sample in samples:
        if (reading := _sample_power(sample)) is not None:
            hour, power_kw = reading
            power[hour] += power_kw
    return power


def hourly_energy(
    session: ChargingSession, samples: Iterable[Any]
) -> dict[datetime, float]:
    """Split a session's energy (kWh) into UTC hours.

    With usable telemetry, each hour gets a share in proportion to the
    power sampled in it; otherwise everything goes into the start hour.
    """
    power = _power_by_hour(samples)
    total_power = math.fsum(power.values())
    if not total_power > 0:
        return {_floor_to_hour(session.start): session.energy_kwh}
    return {
        hour: session.energy_kwh * hour_power / total_power
        for hour, hour_power in sorted(power.items())
    }


def cumulative_rows(
    energy_by_hour: Mapping[datetime, float], starting_sum: float
) -> list[StatisticData]:
    """Hourly statistic rows whose running sum starts at ``starting_sum``."""
    rows: list[StatisticData] = []
    total = starting_sum
    for hour in sorted(energy_by_hour):
        total += energy_by_hour[hour]
        rows.append(StatisticData(start=hour, state=total, sum=total))
    return rows


def _window_start(start_date: date) -> datetime:
    """The UTC hour in which ``start_date`` begins in Home Assistant's zone."""
    return _floor_to_hour(dt_util.start_of_local_day(start_date))


async def _async_hourly_sums(
    hass: HomeAssistant, statistic_id: str, start: datetime, end: datetime | None
) -> list[StatisticsRow]:
    """Stored hourly rows (start and sum) from ``start`` up to ``end``."""
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        start,
        end,
        {statistic_id},
        "hour",
        None,
        {"sum"},
    )
    return result.get(statistic_id, [])


async def _async_sum_before(
    hass: HomeAssistant, statistic_id: str, moment: datetime
) -> float:
    """The cumulative sum of the last row starting before ``moment``, or 0."""
    rows = await _async_hourly_sums(hass, statistic_id, STATISTICS_EPOCH, moment)
    return (rows[-1].get("sum") or 0.0) if rows else 0.0


async def _async_stored_hours(
    hass: HomeAssistant, statistic_id: str, window_start: datetime
) -> list[datetime]:
    """Hours in the window that already have a row from an earlier import."""
    rows = await _async_hourly_sums(hass, statistic_id, window_start, None)
    return [datetime.fromtimestamp(row["start"], UTC) for row in rows]


async def _async_energy_by_device(
    hass: HomeAssistant,
    api: IndraApi,
    sessions: Iterable[ChargingSession],
    window_start: datetime,
) -> dict[str, dict[datetime, float]]:
    """Hourly energy per charger drawn from ``window_start`` on."""
    energy: dict[str, dict[datetime, float]] = defaultdict(lambda: defaultdict(float))
    for session in sessions:
        if session.end is None or session.device_uid is None:
            continue
        samples = await api.get_transaction_telemetry(session.id)
        for hour, kwh in hourly_energy(session, samples).items():
            # Energy drawn earlier belongs to the sum the window continues from.
            if hour >= window_start:
                energy[session.device_uid][hour] += kwh
    return energy


def _local_day(hour: datetime) -> date:
    return dt_util.as_local(hour).date()


def _local_noon(day: date) -> datetime:
    """The UTC hour holding noon of ``day`` in Home Assistant's zone."""
    return _floor_to_hour(datetime.combine(day, LOCAL_NOON, dt_util.get_default_time_zone()))


def _energy_by_local_day(
    energy: Mapping[str, Mapping[datetime, float]],
) -> dict[date, float]:
    totals: dict[date, float] = defaultdict(float)
    for energy_by_hour in energy.values():
        for hour, kwh in energy_by_hour.items():
            totals[_local_day(hour)] += kwh
    return totals


def _add_report_only_days(
    scaled: dict[str, dict[datetime, float]],
    reports: Mapping[date, float | None],
    day_totals: Mapping[date, float],
    charger_uid: str | None,
) -> None:
    """Put report energy for days with no session hours at local noon."""
    if charger_uid is None:
        return
    for day, report_kwh in reports.items():
        if report_kwh and not day_totals.get(day, 0.0) > 0:
            energy_by_hour = scaled.setdefault(charger_uid, {})
            noon = _local_noon(day)
            energy_by_hour[noon] = energy_by_hour.get(noon, 0.0) + report_kwh


def scale_to_daily_reports(
    energy: Mapping[str, Mapping[datetime, float]],
    reports: Mapping[date, float | None],
    charger_uid: str | None,
) -> dict[str, dict[datetime, float]]:
    """Make each local day's hours add up to that day's report energy.

    Every hour of a reported day, on every charger, is scaled by the same
    factor, so the within-day shape is kept. A day without a report (None)
    is left as it is. Report energy on a day with no session hours goes to
    local noon on ``charger_uid``; with no single charger to give it to, it
    is left out.
    """
    day_totals = _energy_by_local_day(energy)
    factors = {
        day: report_kwh / day_totals[day]
        for day, report_kwh in reports.items()
        if report_kwh is not None and day_totals.get(day, 0.0) > 0
    }
    scaled = {
        device_uid: {
            hour: kwh * factors.get(_local_day(hour), 1.0)
            for hour, kwh in energy_by_hour.items()
        }
        for device_uid, energy_by_hour in energy.items()
    }
    _add_report_only_days(scaled, reports, day_totals, charger_uid)
    return scaled


def _only_charger(entry: IndraConfigEntry) -> str | None:
    """The account's charger, if it has exactly one."""
    devices = (entry.runtime_data.coordinator.data or {}).get("devices", {})
    return next(iter(devices)) if len(devices) == 1 else None


async def _async_write_device_rows(
    hass: HomeAssistant,
    device_uid: str,
    energy_by_hour: dict[datetime, float],
    window_start: datetime,
) -> None:
    """Replace one charger's rows in the window with freshly computed ones."""
    metadata = statistic_metadata(device_uid)
    statistic_id = metadata["statistic_id"]
    # Rewrite hours an earlier import filled but that now have no energy
    # (e.g. telemetry arrived since), so they stop showing it.
    for hour in await _async_stored_hours(hass, statistic_id, window_start):
        energy_by_hour.setdefault(hour, 0.0)
    starting_sum = await _async_sum_before(hass, statistic_id, window_start)
    rows = cumulative_rows(energy_by_hour, starting_sum)
    async_add_external_statistics(hass, metadata, rows)
    _LOGGER.debug("Imported %d hourly charging-energy rows", len(rows))


async def async_import_statistics(
    hass: HomeAssistant, entry: IndraConfigEntry, start_date: date
) -> None:
    """Import the energy the entry's finished sessions drew from ``start_date`` on.

    Sessions that started up to SESSION_LOOKBACK earlier are read too, since
    their telemetry can put energy inside the window.

    Raises IndraApiError for API failures, and one of MALFORMED_RESPONSE_ERRORS
    for a response that could not be read.
    """
    runtime = entry.runtime_data
    today = dt_util.now().date()
    sessions = await runtime.history.async_get_sessions(
        start_date - SESSION_LOOKBACK, today
    )
    window_start = _window_start(start_date)
    energy = await _async_energy_by_device(
        hass, runtime.coordinator.api, sessions, window_start
    )
    # Today's report is still growing and its noon may be in the future.
    reports = await runtime.reports.async_daily_energy(
        start_date, today - timedelta(days=1)
    )
    energy = scale_to_daily_reports(energy, reports, _only_charger(entry))
    for device_uid, energy_by_hour in energy.items():
        await _async_write_device_rows(hass, device_uid, energy_by_hour, window_start)


def _validation_error(key: str) -> ServiceValidationError:
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


async def _async_handle_import(call: ServiceCall) -> None:
    """Run indra.import_statistics."""
    hass = call.hass
    entry = loaded_indra_entry(hass, call.data.get(ATTR_CONFIG_ENTRY_ID))
    today = dt_util.now().date()
    start_date = call.data.get(ATTR_START_DATE) or default_start_date(today)
    if start_date > today:
        raise _validation_error("import_start_in_future")
    # Indra keeps no history before EARLIEST_START_DATE; reading from earlier
    # would only walk empty months of the index.
    start_date = max(start_date, EARLIEST_START_DATE)
    try:
        # A whole import is safe to repeat: it rewrites the same rows.
        await async_run_with_token_refresh(
            entry, partial(async_import_statistics, hass, entry, start_date)
        )
    except IndraAuthError as err:
        entry.async_start_reauth(hass)
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="statistics_auth_failed"
        ) from err
    except IndraApiError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="statistics_api_error"
        ) from err
    except MALFORMED_RESPONSE_ERRORS as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="statistics_malformed_response",
        ) from err


@callback
def async_register_statistics_services(hass: HomeAssistant) -> None:
    """Register the indra.import_statistics action."""
    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_STATISTICS,
        _async_handle_import,
        schema=IMPORT_STATISTICS_SCHEMA,
        supports_response=SupportsResponse.NONE,
    )
