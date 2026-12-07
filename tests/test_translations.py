"""Every action and error the integration raises is described for users."""

import json
import re
from pathlib import Path

import pytest
import yaml
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from custom_components.indra.const import DOMAIN

from . import fixtures
from .conftest import mock_api
from .test_services import INDRA_ACTIONS

PACKAGE = Path(__file__).parent.parent / "custom_components" / "indra"
STRINGS = json.loads((PACKAGE / "strings.json").read_text())
ENGLISH = json.loads((PACKAGE / "translations" / "en.json").read_text())
SERVICES = yaml.safe_load((PACKAGE / "services.yaml").read_text())

# Keys passed to an exception (or an entity description) as a literal.
RAISED_KEY = re.compile(r'(?:translation_key=|_validation_error\(|_command_error\()"([a-z_]+)"')


def _raised_keys() -> set[str]:
    return {
        key
        for source in PACKAGE.glob("*.py")
        for key in RAISED_KEY.findall(source.read_text())
    }


def test_the_english_translation_matches_strings_json() -> None:
    assert ENGLISH == STRINGS


def test_the_key_scan_finds_keys_the_code_raises() -> None:
    """Control: the scan below could find a key, so an empty miss list means something."""
    assert {
        "no_charging_session",
        "end_date_before_start_date",
        "switch_command_refused",
    } <= _raised_keys()


def test_every_raised_translation_key_has_a_message() -> None:
    known = set(STRINGS.get("exceptions", {})) | {
        key for platform in STRINGS["entity"].values() for key in platform
    }

    assert _raised_keys() - known == set()


def test_services_yaml_describes_exactly_the_registered_actions() -> None:
    assert set(SERVICES) == INDRA_ACTIONS


@pytest.mark.parametrize("action", sorted(INDRA_ACTIONS))
def test_every_action_field_has_a_name_and_description(action: str) -> None:
    described = STRINGS["services"][action]
    fields = set(SERVICES[action].get("fields", {}))

    assert described["name"] and described["description"]
    assert set(described.get("fields", {})) == fields
    for field in fields:
        assert described["fields"][field]["name"], field
        assert described["fields"][field]["description"], field


async def test_an_action_error_reaches_the_user_as_a_sentence(
    hass: HomeAssistant, config_entry
) -> None:
    """The bare translation key is what users would see if the message were missing."""
    with mock_api(get_active_transactions={"return_value": []}):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        device = dr.async_get(hass).async_get_device({(DOMAIN, fixtures.DEVICE_UID)})
        with pytest.raises(ServiceValidationError) as raised:
            await hass.services.async_call(
                DOMAIN, "pause_charging", {"device_id": device.id}, blocking=True
            )

    # Home Assistant drops the message's closing full stop when it renders it.
    assert str(raised.value) == "There is no charging session in progress on this charger"
