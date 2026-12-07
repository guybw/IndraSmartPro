"""Tests for what every platform and entity shares."""

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform

from custom_components.indra import binary_sensor, sensor, switch
from custom_components.indra.entity import IndraEntity
from custom_components.indra.sensor import IndraMonthlyEnergySensor

from .conftest import mock_api


@pytest.mark.parametrize(
    ("platform", "expected"),
    [(sensor, 0), (binary_sensor, 0), (switch, 1)],
)
def test_platform_limits_parallel_updates(platform, expected) -> None:
    """Read-only platforms rely on the coordinator; commands go one at a time."""
    assert platform.PARALLEL_UPDATES == expected


async def test_every_entity_shares_the_indra_base(hass: HomeAssistant, config_entry) -> None:
    with mock_api():
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        entities = [
            entity
            for platform in entity_platform.async_get_platforms(hass, "indra")
            for entity in platform.entities.values()
        ]

    assert entities
    # The monthly energy sensors follow the history coordinator rather than
    # the charger's, so they cannot share IndraEntity's coordinator type.
    assert all(
        isinstance(entity, IndraEntity | IndraMonthlyEnergySensor) for entity in entities
    )
    assert all(entity.has_entity_name for entity in entities)
