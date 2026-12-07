"""Switch platform for Indra EV Charger."""

from abc import abstractmethod
from functools import partial
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import IndraApiError, IndraAuthError
from .command_services import async_run_with_token_refresh
from .const import DOMAIN
from .coordinator import IndraDataUpdateCoordinator
from .data import IndraConfigEntry
from .entity import IndraEntity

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
        """Show ``state`` at once; revert it and raise if ``command`` fails."""
        self._optimistic_state = state
        self.async_write_ha_state()
        try:
            await self._async_command(command)
        except HomeAssistantError:
            self._optimistic_state = None
            self.async_write_ha_state()
            raise

    async def _async_command(self, command: str) -> None:
        """Send ``command``, turning each way it can fail into an action error.

        An expired login Indra will not renew starts the reauth flow, as a
        failed poll would.
        """
        entry = self.coordinator.config_entry
        job = partial(getattr(self.coordinator.api, command), self._device_uid)
        try:
            accepted = await async_run_with_token_refresh(self.hass, entry, job)
        except IndraAuthError as err:
            entry.async_start_reauth(self.hass)
            raise self._command_error("switch_command_auth_failed") from err
        except IndraApiError as err:
            raise self._command_error("switch_command_api_error") from err
        if not accepted:
            raise self._command_error("switch_command_refused")

    def _command_error(self, key: str) -> HomeAssistantError:
        """An action error naming this switch, with its message from strings.json."""
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"switch": str(self.name)},
        )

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
