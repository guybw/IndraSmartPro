"""Checks on the errors an action raises to the user."""

from homeassistant.exceptions import HomeAssistantError

from custom_components.indra.const import DOMAIN


def assert_translated(err: HomeAssistantError, key: str, **placeholders: str) -> None:
    """``err`` is our translated message ``key`` with exactly ``placeholders``.

    Home Assistant looks the message up by domain and key and fills in the
    placeholders, so a wrong domain or a missing placeholder shows the user
    a bare key or a literal "{mode}" rather than a sentence.
    """
    assert (
        err.translation_domain,
        err.translation_key,
        err.translation_placeholders,
    ) == (DOMAIN, key, placeholders or None)
