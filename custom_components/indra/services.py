"""Actions (services) offered by the Indra integration.

Home Assistant's action-setup rule registers actions once, when the
integration loads, rather than per config entry, so they exist (and can
explain why they cannot run) even when no charger is loaded. Each feature
module provides a registrar that registers its own actions; list it in
SERVICE_REGISTRARS to have it called from async_setup.
"""

from collections.abc import Callable

from homeassistant.core import HomeAssistant, callback

from .command_services import async_register_command_services
from .history_services import async_register_history_services
from .statistics import async_register_statistics_services

type ServiceRegistrar = Callable[[HomeAssistant], None]

SERVICE_REGISTRARS: tuple[ServiceRegistrar, ...] = (
    async_register_history_services,
    async_register_statistics_services,
    async_register_command_services,
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register every Indra action with Home Assistant."""
    for registrar in SERVICE_REGISTRARS:
        registrar(hass)
