"""Pick the Indra config entry an account-wide action should act on."""

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN
from .data import IndraConfigEntry


def _validation_error(key: str) -> ServiceValidationError:
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


def loaded_indra_entry(hass: HomeAssistant, entry_id: str | None) -> IndraConfigEntry:
    """The entry named by ``entry_id``, or the only loaded one when it is None.

    Raises ServiceValidationError when no single loaded Indra entry fits.
    """
    if entry_id is None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise _validation_error("no_loaded_entries")
        if len(entries) > 1:
            raise _validation_error("multiple_entries")
        return entries[0]
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN:
        raise _validation_error("entry_not_found")
    if entry.state is not ConfigEntryState.LOADED:
        raise _validation_error("entry_not_loaded")
    return entry
