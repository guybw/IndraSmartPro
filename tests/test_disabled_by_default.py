"""Readings that change every poll and matter to few users start disabled."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.indra.const import DOMAIN

from . import fixtures
from .conftest import mock_api

NOISY = {
    "sensor.indra_smart_pro_grid_frequency": f"{fixtures.DEVICE_UID}_frequency",
    "sensor.indra_smart_pro_temperature": f"{fixtures.DEVICE_UID}_temperature",
}
VOLTAGE = "sensor.indra_smart_pro_voltage"


async def _set_up(hass: HomeAssistant, entry) -> None:
    with mock_api():
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_noisy_readings_start_disabled_on_a_new_install(
    hass: HomeAssistant, config_entry
) -> None:
    await _set_up(hass, config_entry)
    registry = er.async_get(hass)

    assert hass.states.get(VOLTAGE) is not None, "control: other sensors are created"
    for entity_id in NOISY:
        assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None


async def test_an_existing_install_keeps_its_noisy_readings_enabled(
    hass: HomeAssistant, config_entry
) -> None:
    """The default applies only when the registry has no entry yet.

    Someone upgrading already has an enabled registry entry for each of
    these sensors; Home Assistant keeps its enabled state, so their
    dashboards and automations keep working.
    """
    config_entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for entity_id, unique_id in NOISY.items():
        registry.async_get_or_create(
            "sensor",
            DOMAIN,
            unique_id,
            config_entry=config_entry,
            suggested_object_id=entity_id.split(".", 1)[1],
        )

    with mock_api():
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    for entity_id in NOISY:
        assert registry.async_get(entity_id).disabled_by is None
        assert hass.states.get(entity_id) is not None
