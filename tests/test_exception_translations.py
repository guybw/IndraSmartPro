"""Setup and polling failures reach the user as translated sentences."""

import re
from pathlib import Path

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.indra.api import IndraApiError, IndraAuthError

from .conftest import mock_api

PACKAGE = Path(__file__).parent.parent / "custom_components" / "indra"

# A failure raised with English text in place of a translation key.
UNTRANSLATED_RAISE = re.compile(
    r"raise (?:ConfigEntryNotReady|ConfigEntryAuthFailed|UpdateFailed)\(\s*f?\""
)


async def _set_up(hass: HomeAssistant, entry, **overrides) -> None:
    with mock_api(**overrides):
        entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


def test_the_untranslated_raise_scan_can_find_one() -> None:
    """Control: the pattern below matches the shape it is meant to forbid."""
    assert UNTRANSLATED_RAISE.search('raise UpdateFailed(f"Error: {err}") from err')


def test_no_setup_or_poll_failure_is_raised_with_english_text() -> None:
    offenders = [
        source.name
        for source in PACKAGE.glob("*.py")
        if UNTRANSLATED_RAISE.search(source.read_text())
    ]

    assert offenders == []


async def test_an_unreachable_api_at_setup_explains_the_retry(
    hass: HomeAssistant, config_entry
) -> None:
    await _set_up(
        hass, config_entry, validate_token={"side_effect": IndraApiError("timed out")}
    )

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert config_entry.error_reason_translation_key == "setup_api_unreachable"
    assert config_entry.reason == "Could not reach Indra to check the login: timed out"


async def test_a_lapsed_login_at_setup_explains_the_reauth(
    hass: HomeAssistant, config_entry
) -> None:
    await _set_up(
        hass,
        config_entry,
        validate_token={"return_value": False},
        refresh_token={"return_value": False},
    )

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert config_entry.error_reason_translation_key == "setup_login_expired"
    assert config_entry.reason == (
        "The Indra login has expired and could not be refreshed"
    )


@pytest.mark.parametrize(
    ("method", "error", "key", "message"),
    [
        (
            "get_devices",
            IndraApiError("GET devices returned HTTP 500"),
            "poll_api_error",
            "Error fetching data from Indra: GET devices returned HTTP 500",
        ),
        (
            "get_device_telemetry",
            ValueError("not JSON"),
            "poll_malformed_response",
            "Indra sent a response that could not be read: ValueError",
        ),
    ],
    ids=["api-error", "malformed"],
)
async def test_a_failed_poll_is_explained(
    hass: HomeAssistant, config_entry, method, error, key, message
) -> None:
    await _set_up(hass, config_entry)
    coordinator = config_entry.runtime_data.coordinator
    with mock_api(**{method: {"side_effect": error}}):
        await coordinator.async_refresh()

    assert coordinator.last_exception.translation_key == key
    assert str(coordinator.last_exception) == message


@pytest.mark.parametrize(
    ("refresh", "key", "message"),
    [
        (
            {"return_value": False},
            "poll_login_refused",
            "Indra rejected the login: Authentication failed",
        ),
        (
            {"return_value": True},
            "poll_login_refused_after_refresh",
            "Indra still rejected the login after it was refreshed: "
            "Authentication failed",
        ),
        (
            {"side_effect": IndraApiError("timed out")},
            "token_refresh_failed",
            "Could not refresh the Indra login: timed out",
        ),
    ],
    ids=["refused", "refused-after-refresh", "refresh-unreachable"],
)
async def test_a_refused_login_while_polling_is_explained(
    hass: HomeAssistant, config_entry, refresh, key, message
) -> None:
    await _set_up(hass, config_entry)
    coordinator = config_entry.runtime_data.coordinator
    with mock_api(
        get_devices={"side_effect": IndraAuthError("Authentication failed")},
        refresh_token=refresh,
    ):
        await coordinator.async_refresh()

    assert coordinator.last_exception.translation_key == key
    assert str(coordinator.last_exception) == message


@pytest.mark.parametrize(
    ("error", "key", "message"),
    [
        (
            IndraApiError("timed out"),
            "history_poll_failed",
            "Error fetching charging history: timed out",
        ),
        (
            KeyError("totals"),
            "history_poll_malformed",
            "Indra sent charging history that could not be read: KeyError",
        ),
    ],
    ids=["api-error", "malformed"],
)
async def test_a_failed_history_poll_is_explained(
    hass: HomeAssistant, config_entry, error, key, message
) -> None:
    await _set_up(hass, config_entry, get_transaction_index={"side_effect": error})
    history = config_entry.runtime_data.history_coordinator

    assert history.last_exception.translation_key == key
    assert str(history.last_exception) == message
