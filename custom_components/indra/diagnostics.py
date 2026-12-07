"""Diagnostics download for the Indra EV Charger integration."""

from collections.abc import Callable
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .api import IndraApi, IndraApiError
from .const import CONF_EMAIL, CONF_JWT_TOKEN, CONF_MOBILE_KEY
from .data import IndraConfigEntry

# Keys whose values identify the account holder, their home or their car.
# async_redact_data matches keys exactly, so each spelling Indra uses is
# listed. Supplier, tariff and charge-owner "name" keys are kept: they name
# companies, and they are what a tariff problem is debugged from.
TO_REDACT = frozenset({
    # login
    CONF_EMAIL, CONF_JWT_TOKEN, CONF_MOBILE_KEY,
    "emailAddress", "token", "accessToken", "refreshToken", "mobileKey",
    "mobileToken", "appKey",
    # hardware identifiers
    "deviceMac", "mac", "macAddress", "serial", "serialNumber",
    "deviceSerial", "deviceSerialNumber",
    # home
    "address", "addresses", "address01", "address02", "address1", "address2",
    "address3", "addressL1", "addressL2", "addressLine1", "addressLine2",
    "locationName", "city", "town", "county", "postCode", "postcode",
    "latitude", "longitude", "notes", "note", "installationNotes",
    # account, contact details and people
    "accountId", "accountUId", "accountUid", "displayId", "userId", "userUId",
    "userID", "userUID", "mobileUID", "mobile",
    "firstName", "firstname", "lastName", "surname", "fullName", "displayName",
    # names a person gave their charger or car
    "deviceName", "deviceDescription", "vehicleName",
    # vehicles
    "registration", "registrationNumber", "vrm", "numberPlate",
})

ERROR_KEY = "error"


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IndraConfigEntry
) -> dict[str, Any]:
    """Coordinator data plus firmware, connection, installation and tariff per charger."""
    coordinator = entry.runtime_data.coordinator
    devices = (coordinator.data or {}).get("devices", {})
    details = {
        device_uid: await _device_details(hass, coordinator.api, device_data)
        for device_uid, device_data in devices.items()
    }
    return async_redact_data(
        {
            "entry": {"data": dict(entry.data), "options": dict(entry.options)},
            "coordinator": {
                "last_update_success": coordinator.last_update_success,
                "data": coordinator.data,
            },
            "devices": details,
        },
        TO_REDACT,
    )


async def _device_details(
    hass: HomeAssistant, api: IndraApi, device_data: dict[str, Any]
) -> dict[str, Any]:
    """Details the poll doesn't fetch, each read on its own so one failure is contained."""
    device = device_data.get("device_info", {})
    device_uid = device.get("deviceUID")
    installation_uid = (device.get("location") or {}).get("locationUID")
    installation = (
        await _fetch(hass, api.get_installation, installation_uid)
        if installation_uid
        else None
    )
    return {
        "firmware": await _fetch(hass, api.get_firmware, device_uid),
        "connection_method": await _fetch(hass, api.get_connection_method, device_uid),
        "installation": installation,
        "tariff": await _fetch(hass, api.get_device_tariff, device_uid),
    }


async def _fetch(
    hass: HomeAssistant, method: Callable[[str], Any], uid: str
) -> Any:
    """Call one read in the executor, recording a failure instead of raising.

    Only the error type is kept: messages can repeat a URL, and the whole
    point of the download is to be shared.
    """
    try:
        return await hass.async_add_executor_job(method, uid)
    except (IndraApiError, ValueError) as err:
        return {ERROR_KEY: type(err).__name__}
