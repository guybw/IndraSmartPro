"""Switch platform for Indra EV Charger."""

import logging
from abc import abstractmethod
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import IndraDataUpdateCoordinator
from .data import IndraConfigEntry
from .entity import IndraEntity

_LOGGER = logging.getLogger(__name__)

# Each switch sends a command to the charger; send them one at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IndraConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Indra switches from a config entry."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        switch_class(coordinator, device_uid)
        for device_uid in coordinator.data.get("devices", {})
        for switch_class in (IndraBoostSwitch, IndraLockSwitch, IndraSolarSwitch)
    )


class IndraCommandSwitch(IndraEntity, SwitchEntity):
    """A switch that sends an on/off command and shows it optimistically.

    The charger's reported state lags a command by up to a poll, so the
    switch shows the requested state until the next coordinator update, or
    reverts at once if the command fails.
    """

    _attr_device_class = SwitchDeviceClass.SWITCH
    _key: str
    _turn_on_command: str
    _turn_off_command: str

    def __init__(self, coordinator: IndraDataUpdateCoordinator, device_uid: str) -> None:
        """Initialize the switch."""
        super().__init__(coordinator, device_uid, self._key)
        self._optimistic_state: bool | None = None

    @abstractmethod
    def _reported_state(self) -> bool | None:
        """The state the charger last reported."""

    @property
    def is_on(self) -> bool | None:
        """Return the requested state if a command is pending, else the reported one."""
        if self._optimistic_state is not None:
            return self._optimistic_state
        return self._reported_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send the 'on' command."""
        await self._send(True, self._turn_on_command)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send the 'off' command."""
        await self._send(False, self._turn_off_command)

    async def _send(self, state: bool, command: str) -> None:
        """Show ``state`` at once, and revert it if ``command`` fails."""
        self._optimistic_state = state
        self.async_write_ha_state()
        success = await self.hass.async_add_executor_job(
            getattr(self.coordinator.api, command), self._device_uid
        )
        if not success:
            self._optimistic_state = None
            self.async_write_ha_state()
            _LOGGER.error("Indra command %s failed", command)

    def _handle_coordinator_update(self) -> None:
        """Drop the optimistic state once real data arrives."""
        self._optimistic_state = None
        super()._handle_coordinator_update()


class IndraBoostSwitch(IndraCommandSwitch):
    """Indra boost charging switch."""

    _attr_name = "Boost Charging"
    _attr_icon = "mdi:lightning-bolt"
    _key = "boost"
    _turn_on_command = "start_boost"
    _turn_off_command = "stop_boost"

    def _reported_state(self) -> bool:
        props = self.device_data.get("properties", {})
        return props.get("boost", {}).get("settingValue", "False") == "True"


class IndraLockSwitch(IndraCommandSwitch):
    """Indra charger lock switch."""

    _attr_name = "Lock Charger"
    _attr_icon = "mdi:lock"
    _key = "lock"
    _turn_on_command = "lock_charger"
    _turn_off_command = "unlock_charger"

    def _reported_state(self) -> bool:
        props = self.device_data.get("properties", {})
        return props.get("deviceLocked", {}).get("settingValue", "False") == "True"


class IndraSolarSwitch(IndraCommandSwitch):
    """Indra solar matching switch."""

    _attr_name = "Solar Matching"
    _attr_icon = "mdi:solar-power"
    _key = "solar"
    _turn_on_command = "enable_solar"
    _turn_off_command = "disable_solar"

    def _reported_state(self) -> bool | None:
        solar = self.device_data.get("solar", {})
        if solar:
            return solar.get("enabled", False)
        return None

    @property
    def available(self) -> bool:
        """Unavailable when polling fails or the charger reports no solar status."""
        return super().available and self.device_data.get("solar") is not None
