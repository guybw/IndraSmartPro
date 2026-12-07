"""Entity names and icons come from strings.json and icons.json, not Python."""

import json
import re
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import mock_api

PACKAGE = Path(__file__).parent.parent / "custom_components" / "indra"
STRINGS = json.loads((PACKAGE / "strings.json").read_text())
ICONS = json.loads((PACKAGE / "icons.json").read_text())

# hassfest accepts only these characters in an icons.json state key.
STATE_KEY = re.compile(r"^[a-z0-9_-]+$")


@pytest.fixture
async def registry_entries(
    hass: HomeAssistant, config_entry, all_entities_enabled
) -> list[er.RegistryEntry]:
    """Every entity of a loaded entry, the disabled-by-default ones included."""
    with mock_api():
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        yield er.async_entries_for_config_entry(er.async_get(hass), config_entry.entry_id)


async def test_every_entity_is_named_by_a_translation(registry_entries) -> None:
    untranslated = [
        entry.entity_id
        for entry in registry_entries
        if entry.translation_key not in STRINGS["entity"].get(entry.domain, {})
    ]

    assert registry_entries
    assert untranslated == []


async def test_no_entity_sets_its_icon_in_python(
    hass: HomeAssistant, registry_entries
) -> None:
    """An icon set in Python would override icons.json, state icons included."""
    with_icon = [
        entry.entity_id
        for entry in registry_entries
        if entry.original_icon or "icon" in hass.states.get(entry.entity_id).attributes
    ]

    assert with_icon == []


async def test_every_entity_without_a_device_class_icon_has_one_in_icons_json(
    registry_entries,
) -> None:
    """Entities with a device class but no entry keep that class's icon."""
    entity_icons = ICONS["entity"]
    missing = [
        entry.entity_id
        for entry in registry_entries
        if entry.original_device_class is None
        and "default" not in entity_icons.get(entry.domain, {}).get(entry.translation_key, {})
    ]

    assert missing == []


def test_icons_json_names_only_translated_entities() -> None:
    stray = {
        (platform, key)
        for platform, icons in ICONS["entity"].items()
        for key in icons
        if key not in STRINGS["entity"].get(platform, {})
    }

    assert stray == set()


def test_state_icon_keys_are_ones_hassfest_accepts() -> None:
    keys = [
        state
        for icons in ICONS["entity"].values()
        for icon in icons.values()
        for state in icon.get("state", {})
    ]

    assert keys, "control: there are state icons to check"
    assert [key for key in keys if not STATE_KEY.match(key)] == []


def test_the_cable_state_icon_shows_whether_a_cable_is_in() -> None:
    cable = ICONS["entity"]["sensor"]["cable_state"]["state"]

    assert cable["unplugged"] != cable["charging"]
