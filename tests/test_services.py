"""Tests for registering the integration's actions."""

from unittest.mock import MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.indra import services
from custom_components.indra.const import DOMAIN


async def test_setting_up_the_integration_runs_every_service_registrar(
    hass: HomeAssistant,
) -> None:
    """Actions are registered once for the integration, not per config entry."""
    registrars = (MagicMock(), MagicMock())

    with patch.object(services, "SERVICE_REGISTRARS", registrars):
        assert await async_setup_component(hass, DOMAIN, {})

    for registrar in registrars:
        registrar.assert_called_once_with(hass)



INDRA_ACTIONS = {
    "get_sessions",
    "import_statistics",
    "pause_charging",
    "resume_charging",
    "interrupt_charging",
}


async def test_every_indra_action_exists_once_the_integration_is_set_up(
    hass: HomeAssistant,
) -> None:
    """Without listing a registrar here, its actions exist only in the tests."""
    assert await async_setup_component(hass, DOMAIN, {})

    assert set(hass.services.async_services_for_domain(DOMAIN)) == INDRA_ACTIONS
