"""A charger taken off the Indra account does not leave a device behind."""

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from custom_components.indra import async_remove_config_entry_device
from custom_components.indra.const import DOMAIN

from . import fixtures
from .conftest import mock_api

SECOND_UID = "66666666-7777-4888-8999-000000000000"
SECOND_CHARGER = {**fixtures.DEVICES[0], "deviceUID": SECOND_UID}
BOTH_CHARGERS = [*fixtures.DEVICES, SECOND_CHARGER]


async def _set_up(hass: HomeAssistant, entry, chargers: list[dict]) -> None:
    with mock_api(get_devices={"return_value": chargers}):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def _poll(hass: HomeAssistant, entry, chargers: list[dict]) -> None:
    with mock_api(get_devices={"return_value": chargers}):
        await entry.runtime_data.coordinator.async_refresh()
        await hass.async_block_till_done()


def _device(hass: HomeAssistant, uid: str) -> dr.DeviceEntry | None:
    return dr.async_get(hass).async_get_device({(DOMAIN, uid)})


def _entity_ids_of(hass: HomeAssistant, entry, uid: str) -> list[str]:
    return [
        entity.entity_id
        for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if entity.unique_id.startswith(uid)
    ]


async def test_a_charger_gone_from_the_account_loses_its_device_and_entities(
    hass: HomeAssistant, config_entry
) -> None:
    await _set_up(hass, config_entry, BOTH_CHARGERS)
    assert _device(hass, SECOND_UID), "control: the second charger had a device"
    assert _entity_ids_of(hass, config_entry, SECOND_UID), "control: and entities"

    await _poll(hass, config_entry, fixtures.DEVICES)

    assert _device(hass, SECOND_UID) is None
    assert _entity_ids_of(hass, config_entry, SECOND_UID) == []
    assert _device(hass, fixtures.DEVICE_UID) is not None


async def test_a_charger_removed_while_home_assistant_was_stopped_is_cleaned_up(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, SECOND_UID)}
    )

    await _set_up(hass, config_entry, fixtures.DEVICES)

    assert _device(hass, SECOND_UID) is None


async def test_an_empty_charger_list_removes_no_devices(
    hass: HomeAssistant, config_entry
) -> None:
    """An account always has a charger (setup requires one), so an empty
    list is more likely an Indra glitch than every charger being removed.
    Removing the devices would delete their entities until the next reload.
    """
    await _set_up(hass, config_entry, fixtures.DEVICES)

    await _poll(hass, config_entry, [])

    assert _device(hass, fixtures.DEVICE_UID) is not None


async def test_a_charger_still_on_the_account_cannot_be_removed_by_hand(
    hass: HomeAssistant, config_entry
) -> None:
    await _set_up(hass, config_entry, fixtures.DEVICES)
    device = _device(hass, fixtures.DEVICE_UID)

    assert config_entry.supports_remove_device
    assert not await async_remove_config_entry_device(hass, config_entry, device)


async def test_a_charger_no_longer_on_the_account_can_be_removed_by_hand(
    hass: HomeAssistant, config_entry
) -> None:
    await _set_up(hass, config_entry, fixtures.DEVICES)
    # Left behind, as by a poll that returned no chargers at all.
    stale = dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, SECOND_UID)}
    )

    assert await async_remove_config_entry_device(hass, config_entry, stale)
