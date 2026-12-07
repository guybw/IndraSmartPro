"""Tests for the config entry diagnostics download."""

import copy
import json
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from custom_components.indra.api import IndraApiError, IndraAuthError
from custom_components.indra.diagnostics import (
    TO_REDACT,
    async_get_config_entry_diagnostics,
)

from . import fixtures
from .conftest import mock_api

SWAGGER = Path(__file__).parent.parent / "docs" / "swagger-operations.json"
INSTALLATION = "3f1c2a9e-0000-4000-8000-00000000c001"

# Distinctive stand-ins for every kind of private value Indra returns, so a
# leak is found by searching the output for the value itself.
SECRET_MAC = "de:ad:be:ef:00:01"
SECRET_SERIAL = "SERIAL-ZQ-7731"
SECRET_POSTCODE = "ZZ9 9ZZ"
SECRET_ADDRESS = "17 Leaky Lane"
SECRET_CITY = "Secretborough"
SECRET_LATITUDE = 51.123456
SECRET_LONGITUDE = -1.654321
SECRET_ACCOUNT_ID = "3f1c2a9e-0000-4000-8000-0000000acc01"
SECRET_DISPLAY_ID = "ACC-998877"
SECRET_FIRST_NAME = "Wilhelmina"
SECRET_LAST_NAME = "Quigglesworth"
SECRET_DEVICE_NAME = "Wilhelmina's charger"
SECRET_REGISTRATION = "QZ26 LKY"
SECRET_INSTALLER_NOTE = "Key under the mat at 17 Leaky Lane"
SECRET_CONNECTION_SERIAL = "MODEM-55AA"
SECRET_ADDRESS_SECOND_LINE = "Flat 2, Quigley House"
SECRET_DEVICE_DESCRIPTION = "Wilhelmina's garage"

DEVICE = {
    **fixtures.DEVICES[0],
    "deviceMac": SECRET_MAC,
    "deviceName": SECRET_DEVICE_NAME,
    "deviceDescription": SECRET_DEVICE_DESCRIPTION,
    "serialNumber": SECRET_SERIAL,
    "accountUId": SECRET_ACCOUNT_ID,
    "location": {
        "locationUID": INSTALLATION,
        "country": "UK",
        "address01": SECRET_ADDRESS,
        "address02": SECRET_ADDRESS_SECOND_LINE,
        "city": SECRET_CITY,
        "postCode": SECRET_POSTCODE,
        "latitude": SECRET_LATITUDE,
        "longitude": SECRET_LONGITUDE,
    },
}

SCENARIO = {
    **fixtures.SCENARIOS["idle"],
    "devices": [DEVICE],
    "transaction": {
        **fixtures.TRANSACTION,
        "vehicle": {"registration": SECRET_REGISTRATION, "vrm": SECRET_REGISTRATION},
        "user": {"firstName": SECRET_FIRST_NAME, "lastName": SECRET_LAST_NAME},
        "accountId": SECRET_ACCOUNT_ID,
        "displayId": SECRET_DISPLAY_ID,
    },
}

FIRMWARE = {
    "currentDeviceFirmware": {"displayVersion": "4.2.1", "internalVersion": "421"},
    "latestAvailableFirmware": {"displayVersion": "4.2.1", "internalVersion": "421"},
    "isUpdateAvailable": False,
}
CONNECTION = {"connectionMethod": "wifi", "macAddress": SECRET_MAC, "serial": SECRET_CONNECTION_SERIAL}
INSTALLATION_RECORD = {
    "installationUid": INSTALLATION,
    "state": "complete",
    "notes": SECRET_INSTALLER_NOTE,
    "installationNotes": [{"timeStamp": "2024-08-01T10:00:00Z", "note": SECRET_INSTALLER_NOTE}],
    "settings": [{"key": "ctClamp", "value": "true"}],
}
TARIFF = {"name": "Intelligent Octopus Go", "tariffUid": INSTALLATION}

SECRETS = [
    SECRET_MAC, SECRET_SERIAL, SECRET_POSTCODE, SECRET_ADDRESS, SECRET_CITY,
    str(SECRET_LATITUDE), str(SECRET_LONGITUDE), SECRET_ACCOUNT_ID,
    SECRET_DISPLAY_ID, SECRET_FIRST_NAME, SECRET_LAST_NAME, SECRET_DEVICE_NAME,
    SECRET_REGISTRATION, SECRET_INSTALLER_NOTE, SECRET_CONNECTION_SERIAL,
    SECRET_ADDRESS_SECOND_LINE, SECRET_DEVICE_DESCRIPTION,
    fixtures.EMAIL, "00000000-0000-4000-8000-000000000001", "x" * 64,
]


def _detail_mocks(**overrides):
    """mock_api overrides for the per-device detail calls diagnostics makes."""
    mocks = {
        "get_firmware": {"return_value": FIRMWARE},
        "get_connection_method": {"return_value": CONNECTION},
        "get_installation": {"return_value": INSTALLATION_RECORD},
        "get_device_tariff": {"return_value": TARIFF},
    }
    mocks.update(overrides)
    return mocks


async def _diagnostics(hass: HomeAssistant, entry, **overrides) -> dict:
    """Set up the entry against the private scenario and return its diagnostics."""
    with mock_api(copy.deepcopy(SCENARIO), **_detail_mocks(**overrides)):
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        return await async_get_config_entry_diagnostics(hass, entry)


async def test_diagnostics_never_contain_private_values(hass: HomeAssistant, config_entry) -> None:
    text = json.dumps(await _diagnostics(hass, config_entry), default=str)

    leaked = [secret for secret in SECRETS if secret in text]
    assert leaked == []


async def test_diagnostics_keep_the_charger_details_needed_to_debug(
    hass: HomeAssistant, config_entry
) -> None:
    result = await _diagnostics(hass, config_entry)

    details = result["devices"][fixtures.DEVICE_UID]
    assert (
        details["firmware"]["currentDeviceFirmware"]["displayVersion"],
        details["connection_method"]["connectionMethod"],
        details["installation"]["state"],
        details["tariff"]["name"],
        result["coordinator"]["data"]["devices"][fixtures.DEVICE_UID]["properties"]["chargerMode"]["settingValue"],
    ) == ("4.2.1", "wifi", "complete", "Intelligent Octopus Go", "IDLE")


@pytest.mark.parametrize("error", [IndraApiError("HTTP 500"), IndraAuthError("expired")])
async def test_a_failing_detail_call_is_recorded_without_losing_the_rest(
    hass: HomeAssistant, config_entry, error
) -> None:
    result = await _diagnostics(
        hass, config_entry, get_firmware={"side_effect": error}
    )

    details = result["devices"][fixtures.DEVICE_UID]
    assert (details["firmware"], details["tariff"]["name"]) == (
        {"error": type(error).__name__},
        "Intelligent Octopus Go",
    )


async def test_a_charger_without_a_location_skips_the_installation(
    hass: HomeAssistant, config_entry
) -> None:
    scenario = copy.deepcopy(SCENARIO)
    del scenario["devices"][0]["location"]
    with mock_api(scenario, **_detail_mocks()) as mocks:
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        result = await async_get_config_entry_diagnostics(hass, config_entry)

    assert result["devices"][fixtures.DEVICE_UID]["installation"] is None
    mocks["get_installation"].assert_not_called()


async def test_an_installation_id_that_is_not_a_uuid_is_recorded_not_requested(
    hass: HomeAssistant, config_entry
) -> None:
    """The real client refuses the id before any request is made."""
    mocks = _detail_mocks()
    del mocks["get_installation"]
    with mock_api(fixtures.SCENARIOS["idle"], **mocks):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        result = await async_get_config_entry_diagnostics(hass, config_entry)

    assert result["devices"][fixtures.DEVICE_UID]["installation"] == {"error": "ValueError"}


async def test_home_assistant_serves_the_diagnostics_download(
    hass: HomeAssistant, hass_client, config_entry
) -> None:
    with mock_api(copy.deepcopy(SCENARIO), **_detail_mocks()):
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        result = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)

    assert result["devices"][fixtures.DEVICE_UID]["connection_method"]["connectionMethod"] == "wifi"


# Every swagger property that holds an address, a contact detail, a login
# secret or a name a person chose. TO_REDACT matches keys exactly, so each
# spelling Indra uses must be listed.
SWAGGER_PRIVATE_KEYS = {
    "address", "address01", "address02", "address1", "address2", "addressL1",
    "addressL2", "addresses", "appKey", "deviceDescription", "deviceMac",
    "deviceName", "displayName", "email", "firstName", "firstname",
    "installationNotes", "latitude", "locationName", "longitude", "mac",
    "macAddress", "mobile", "mobileKey", "mobileToken", "mobileUID", "note",
    "notes", "postCode", "postcode", "surname", "userID", "userUID",
    "vehicleName", "vrm",
}


def _swagger_property_names() -> set[str]:
    names: set[str] = set()
    pending = [json.loads(SWAGGER.read_text())]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                names.update(properties)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return names


def test_the_private_keys_are_spelled_as_the_swagger_spells_them() -> None:
    """Control: a misspelt key here would make the next test pass vacuously."""
    assert SWAGGER_PRIVATE_KEYS - _swagger_property_names() == set()


def test_every_private_swagger_key_is_redacted() -> None:
    assert SWAGGER_PRIVATE_KEYS - TO_REDACT == set()
