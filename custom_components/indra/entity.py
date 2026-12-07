"""Base entity shared by every Indra platform."""

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IndraDataUpdateCoordinator

MANUFACTURER = "Indra"
DEFAULT_MODEL_NAME = "Smart PRO"
DEFAULT_CAPACITY_KW = 7


def build_device_info(device_uid: str, device: dict[str, Any]) -> DeviceInfo:
    """Describe one charger for the device registry from its API record."""
    model = device.get("deviceModel", {})
    return DeviceInfo(
        identifiers={(DOMAIN, device_uid)},
        name=f"Indra {model.get('deviceModel', 'Charger')}",
        manufacturer=MANUFACTURER,
        model=(
            f"{model.get('deviceModel', DEFAULT_MODEL_NAME)} "
            f"{model.get('deviceCapacity', DEFAULT_CAPACITY_KW)}kW"
        ),
        sw_version=device.get("firmwareVersion"),
    )


class IndraEntity(CoordinatorEntity[IndraDataUpdateCoordinator]):
    """An entity belonging to one Indra charger."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: IndraDataUpdateCoordinator, device_uid: str, key: str
    ) -> None:
        """Attach the entity to a charger; ``key`` makes its unique id."""
        super().__init__(coordinator)
        self._device_uid = device_uid
        self._attr_unique_id = f"{device_uid}_{key}"
        # The name (strings.json) and icon (icons.json) are looked up by the
        # same key that makes the unique id, so the three cannot drift apart.
        self._attr_translation_key = key
        device = self.device_data.get("device_info", {})
        self._attr_device_info = build_device_info(device_uid, device)

    @property
    def device_data(self) -> dict[str, Any]:
        """This charger's slice of the latest coordinator data."""
        device_data: dict[str, Any] = self.coordinator.data.get("devices", {}).get(
            self._device_uid, {}
        )
        return device_data
