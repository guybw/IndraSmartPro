"""Sensor platform for Indra EV Charger."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .coordinator import IndraDataUpdateCoordinator
from .data import IndraConfigEntry
from .entity import IndraEntity, build_device_info
from .history_coordinator import (
    EnergySummary,
    IndraHistoryCoordinator,
    MonthlyHistory,
)

_LOGGER = logging.getLogger(__name__)

# The coordinator does all polling, so entity updates need no limit.
PARALLEL_UPDATES = 0


# Status sensors from device properties
STATUS_SENSOR_DESCRIPTIONS = [
    SensorEntityDescription(
        key="charger_mode",
        name="Charger Mode",
        icon="mdi:ev-station",
    ),
    SensorEntityDescription(
        key="cable_state",
        name="Charger State",
        icon="mdi:ev-plug-type2",
    ),
    SensorEntityDescription(
        key="boost",
        name="Boost Active",
        icon="mdi:lightning-bolt",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="device_locked",
        name="Locked",
        icon="mdi:lock",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IndraConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Indra sensors from a config entry."""
    coordinator = entry.runtime_data.coordinator
    history_coordinator = entry.runtime_data.history_coordinator

    entities = []
    for device_uid, device_data in coordinator.data.get("devices", {}).items():
        entities.extend(
            IndraStatusSensor(coordinator, device_uid, description)
            for description in STATUS_SENSOR_DESCRIPTIONS
        )
        entities.extend(
            sensor_class(coordinator, device_uid) for sensor_class in FIXED_SENSORS
        )
        entities.extend(
            IndraMonthlyEnergySensor(
                history_coordinator,
                device_uid,
                device_data.get("device_info", {}),
                description,
            )
            for description in MONTHLY_ENERGY_DESCRIPTIONS
        )

    async_add_entities(entities)


class _FixedKeySensor(IndraEntity, SensorEntity):
    """A sensor whose unique id suffix is set by its class."""

    _key: str

    def __init__(self, coordinator: IndraDataUpdateCoordinator, device_uid: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_uid, self._key)


class IndraStatusSensor(IndraEntity, SensorEntity):
    """Indra EV Charger status sensor."""

    def __init__(
        self,
        coordinator: IndraDataUpdateCoordinator,
        device_uid: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, device_uid, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | None:
        """Return the state of the sensor."""
        props = self.device_data.get("properties", {})

        key_map = {
            "charger_mode": "chargerMode",
            "cable_state": "cableState",
            "boost": "boost",
            "device_locked": "deviceLocked",
        }

        api_key = key_map.get(self.entity_description.key)
        if api_key and api_key in props:
            return props[api_key].get("settingValue")

        return None


class IndraPowerSensor(_FixedKeySensor):
    """Indra charging power sensor."""

    _attr_name = "Charging Power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:flash"
    _key = "power"

    @property
    def native_value(self) -> float | None:
        """Return the charging power in kW."""
        telemetry = self.device_data.get("device_telemetry", {})
        data = telemetry.get("data", {})

        power_w = data.get("powerToEv")
        if power_w is not None:
            return round(power_w / 1000, 2)  # Convert W to kW
        return 0.0


class IndraCurrentSensor(_FixedKeySensor):
    """Indra charging current sensor."""

    _attr_name = "Charging Current"
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:current-ac"
    _key = "current"

    @property
    def native_value(self) -> float | None:
        """Return the charging current in Amps."""
        telemetry = self.device_data.get("device_telemetry", {})
        data = telemetry.get("data", {})

        current = data.get("current")
        if current is not None:
            return round(current, 1)
        return 0.0


class IndraVoltageSensor(_FixedKeySensor):
    """Indra voltage sensor."""

    _attr_name = "Voltage"
    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:sine-wave"
    _key = "voltage"

    @property
    def native_value(self) -> float | None:
        """Return the voltage."""
        telemetry = self.device_data.get("device_telemetry", {})
        data = telemetry.get("data", {})

        voltage = data.get("voltage")
        if voltage is not None:
            return round(voltage, 1)
        return None


class IndraTemperatureSensor(_FixedKeySensor):
    """Indra temperature sensor."""

    _attr_name = "Temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:thermometer"
    _key = "temperature"

    @property
    def native_value(self) -> float | None:
        """Return the temperature."""
        telemetry = self.device_data.get("device_telemetry", {})
        data = telemetry.get("data", {})

        temp = data.get("temp")
        if temp is not None:
            return round(temp, 1)
        return None


class IndraCurrentSessionEnergySensor(_FixedKeySensor):
    """Indra current session energy - calculated from activeEnergyToEv delta since charging started."""

    _attr_name = "Current Session Energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:battery-charging"
    _key = "current_session_energy"

    @property
    def native_value(self) -> float | None:
        """Return the current session energy in kWh."""
        baseline = self.device_data.get("session_energy_baseline")
        telemetry = self.device_data.get("device_telemetry", {})
        current_energy_wh = telemetry.get("data", {}).get("activeEnergyToEv")

        if baseline is not None and current_energy_wh is not None:
            delta = (current_energy_wh - baseline) / 1000
            return round(max(0, delta), 2)
        return 0.0


class IndraSessionEnergySensor(_FixedKeySensor):
    """Indra session energy sensor - energy from the last completed charging session."""

    _attr_name = "Last Session Energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL
    _attr_icon = "mdi:battery-charging"
    _key = "session_energy"

    @property
    def native_value(self) -> float | None:
        """Return the session energy in kWh."""
        txn = self.device_data.get("current_transaction")

        if txn:
            totals = txn.get("totals", {})
            energy = totals.get("energyImportedKwh")
            if energy is not None:
                return round(energy, 2)
        return 0.0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        txn = self.device_data.get("current_transaction")

        if txn:
            totals = txn.get("totals", {})
            return {
                "session_start": txn.get("start"),
                "session_end": txn.get("end"),
                "range_added_miles": totals.get("rangeMiles"),
            }
        return {}


class IndraTotalEnergySensor(_FixedKeySensor):
    """Indra total energy sensor - lifetime energy delivered."""

    _attr_name = "Total Energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_icon = "mdi:counter"
    _key = "total_energy"

    @property
    def native_value(self) -> float | None:
        """Return the total energy in kWh."""
        telemetry = self.device_data.get("device_telemetry", {})
        data = telemetry.get("data", {})

        # activeEnergyToEv is in Wh
        energy_wh = data.get("activeEnergyToEv")
        if energy_wh is not None:
            return round(energy_wh / 1000, 2)  # Convert Wh to kWh
        return None


class IndraCtClampSensor(_FixedKeySensor):
    """Indra CT clamp sensor - grid power measurement."""

    _attr_name = "Grid Power (CT Clamp)"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:transmission-tower"
    _key = "ct_clamp"

    @property
    def native_value(self) -> float | None:
        """Return the CT clamp power in kW."""
        telemetry = self.device_data.get("device_telemetry", {})
        data = telemetry.get("data", {})

        ct_power_w = data.get("ctClamp")
        if ct_power_w is not None:
            return round(ct_power_w / 1000, 2)  # Convert W to kW
        return None


class IndraFrequencySensor(_FixedKeySensor):
    """Indra grid frequency sensor."""

    _attr_name = "Grid Frequency"
    _attr_device_class = SensorDeviceClass.FREQUENCY
    _attr_native_unit_of_measurement = "Hz"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:sine-wave"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _key = "frequency"

    @property
    def native_value(self) -> float | None:
        """Return the grid frequency in Hz."""
        telemetry = self.device_data.get("device_telemetry", {})
        data = telemetry.get("data", {})

        freq = data.get("freq")
        if freq is not None:
            return round(freq, 2)
        return None


class IndraScheduleSensor(_FixedKeySensor):
    """Indra charging schedule sensor."""

    _attr_name = "Charging Schedule"
    _attr_icon = "mdi:calendar-clock"
    _key = "schedule"

    @property
    def _schedule(self) -> dict[str, Any] | None:
        """Get the first (active) schedule."""
        schedules = self.device_data.get("schedules", [])
        return schedules[0] if schedules else None

    @property
    def native_value(self) -> str | None:
        """Return the schedule name."""
        schedule = self._schedule
        if schedule:
            return schedule.get("name")
        return "No schedule"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return schedule details as attributes."""
        schedule = self._schedule
        if not schedule:
            return {}

        timing = schedule.get("timing", {})
        target = schedule.get("target", {})

        start = timing.get("start", "")
        end = timing.get("end", "")
        # Format times from "23:30:00" to "23:30"
        if start and len(start) >= 5:
            start = start[:5]
        if end and len(end) >= 5:
            end = end[:5]

        return {
            "start_time": start,
            "end_time": end,
            "days": schedule.get("recurrence", ""),
            "target_value": target.get("value"),
            "target_unit": target.get("unit"),
        }


FIXED_SENSORS: tuple[type[_FixedKeySensor], ...] = (
    IndraPowerSensor,
    IndraCurrentSensor,
    IndraVoltageSensor,
    IndraTemperatureSensor,
    IndraCurrentSessionEnergySensor,
    IndraSessionEnergySensor,
    IndraTotalEnergySensor,
    IndraCtClampSensor,
    IndraFrequencySensor,
    IndraScheduleSensor,
)


@dataclass(frozen=True, kw_only=True)
class MonthlyEnergyDescription(SensorEntityDescription):
    """A monthly energy sensor: which month it sums, and when that month began."""

    summary: Callable[[MonthlyHistory, str], EnergySummary]
    last_reset: Callable[[MonthlyHistory], datetime] | None = None


def _start_of_this_month(history: MonthlyHistory) -> datetime:
    return dt_util.start_of_local_day(history.this_month_start)


# Monthly totals are shown to the nearest 10 Wh, as Indra reports them.
MONTHLY_ENERGY_DISPLAY_PRECISION = 2

# Each name is the fallback for its strings.json translation and matches it
# exactly, so entity ids do not depend on whether translations have loaded.
MONTHLY_ENERGY_DESCRIPTIONS: tuple[MonthlyEnergyDescription, ...] = (
    MonthlyEnergyDescription(
        key="energy_this_month",
        translation_key="energy_this_month",
        name="Energy this month",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=MONTHLY_ENERGY_DISPLAY_PRECISION,
        # TOTAL with a monthly last_reset, not TOTAL_INCREASING, so statistics
        # read the drop on the 1st as a new cycle rather than a meter fault.
        state_class=SensorStateClass.TOTAL,
        summary=MonthlyHistory.this_month_summary,
        last_reset=_start_of_this_month,
    ),
    MonthlyEnergyDescription(
        key="energy_last_month",
        translation_key="energy_last_month",
        name="Energy last month",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=MONTHLY_ENERGY_DISPLAY_PRECISION,
        summary=MonthlyHistory.last_month_summary,
    ),
)


class IndraMonthlyEnergySensor(
    CoordinatorEntity[IndraHistoryCoordinator], SensorEntity
):
    """Energy charged in a calendar month, summed from Indra's session history."""

    _attr_has_entity_name = True
    entity_description: MonthlyEnergyDescription

    def __init__(
        self,
        coordinator: IndraHistoryCoordinator,
        device_uid: str,
        device: dict[str, Any],
        description: MonthlyEnergyDescription,
    ) -> None:
        """Attach the sensor to one charger's monthly totals."""
        super().__init__(coordinator)
        self.entity_description = description
        self._device_uid = device_uid
        self._attr_unique_id = f"{device_uid}_{description.key}"
        self._attr_device_info = build_device_info(device_uid, device)

    @property
    def available(self) -> bool:
        """Unavailable until the history has been read at least once."""
        return super().available and self.coordinator.data is not None

    @property
    def _summary(self) -> EnergySummary:
        return self.entity_description.summary(self.coordinator.data, self._device_uid)

    @property
    def native_value(self) -> float:
        """Kilowatt-hours charged in the month."""
        return self._summary.energy_kwh

    @property
    def last_reset(self) -> datetime | None:
        """When the month being summed began, for the TOTAL sensor."""
        if self.entity_description.last_reset is None:
            return None
        return self.entity_description.last_reset(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """How many sessions there were, and each charge owner's share."""
        summary = self._summary
        return {
            "session_count": summary.session_count,
            "energy_kwh_by_charge_owner": summary.energy_kwh_by_charge_owner,
        }
