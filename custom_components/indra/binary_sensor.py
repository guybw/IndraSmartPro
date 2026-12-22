"""Binary sensor platform for Indra EV Charger."""

import logging

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CABLE_STATES_UNPLUGGED
from .coordinator import IndraDataUpdateCoordinator
from .data import IndraConfigEntry
from .entity import IndraEntity

_LOGGER = logging.getLogger(__name__)

# The coordinator does all polling, so entity updates need no limit.
PARALLEL_UPDATES = 0


# Binary sensor descriptions for device properties
BINARY_SENSOR_DESCRIPTIONS = [
    BinarySensorEntityDescription(
        key="connected",
        name="Connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        icon="mdi:wifi",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="charging",
        name="Charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        icon="mdi:battery-charging",
    ),
    BinarySensorEntityDescription(
        key="cable_connected",
        name="Cable Connected",
        device_class=BinarySensorDeviceClass.PLUG,
        icon="mdi:ev-plug-type2",
    ),
    BinarySensorEntityDescription(
        key="supply_issue",
        name="Supply Issue",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:alert-circle",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="charge_interrupted",
        name="Charge Interrupted",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:alert",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="device_fault",
        name="Device Fault",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:alert-octagon",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="low_current",
        name="Low Current Warning",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:current-ac",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IndraConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Indra binary sensors from a config entry."""
    coordinator = entry.runtime_data.coordinator

    async_add_entities(
        IndraBinarySensor(coordinator, device_uid, description)
        for device_uid in coordinator.data.get("devices", {})
        for description in BINARY_SENSOR_DESCRIPTIONS
    )



class IndraBinarySensor(IndraEntity, BinarySensorEntity):
    """Indra EV Charger binary sensor."""

    def __init__(
        self,
        coordinator: IndraDataUpdateCoordinator,
        device_uid: str,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor."""
        super().__init__(coordinator, device_uid, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        props = self.device_data.get("properties", {})
        telemetry = self.device_data.get("device_telemetry", {})

        key = self.entity_description.key

        if key == "connected":
            # Inverse of disconnected
            disconnected = props.get("disconnected", {}).get("settingValue", "False")
            return disconnected != "True"

        elif key == "charging":
            # Check if actively charging from telemetry
            state = telemetry.get("state", "")
            return state == "charging"

        elif key == "cable_connected":
            # Any state other than a known-unplugged one means the cable is
            # in (see CABLE_STATES_UNPLUGGED for why this is a denylist).
            # No cableState at all is unknown, not "plugged in".
            cable_state = props.get("cableState", {}).get("settingValue") or ""
            if not cable_state:
                return None
            return cable_state not in CABLE_STATES_UNPLUGGED

        elif key == "supply_issue":
            return props.get("chargeInterruptedSupplyIssue", {}).get("settingValue") == "True"

        elif key == "charge_interrupted":
            supply = props.get("chargeInterruptedSupplyIssue", {}).get("settingValue") == "True"
            unknown = props.get("chargeInterruptedUnknown", {}).get("settingValue") == "True"
            return supply or unknown

        elif key == "device_fault":
            temp_fault = props.get("deviceInoperableTemporary", {}).get("settingValue") == "True"
            diag_fault = props.get("deviceInoperableDiagnosed", {}).get("settingValue") == "True"
            not_auth = props.get("deviceNotAuthorised", {}).get("settingValue") == "True"
            return temp_fault or diag_fault or not_auth

        elif key == "low_current":
            operable = props.get("lowCurrentOperable", {}).get("settingValue") == "True"
            inoperable = props.get("lowCurrentInoperable", {}).get("settingValue") == "True"
            not_accepting = props.get("notAcceptingCurrent", {}).get("settingValue") == "True"
            return operable or inoperable or not_accepting

        return None
