"""Tests for the config flow: first login, logging in again (reauth) and options."""

from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.indra import config_flow
from custom_components.indra.api import IndraApi, IndraApiError, IndraAuthError
from custom_components.indra.const import (
    CONF_JWT_TOKEN,
    CONF_MOBILE_KEY,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

from . import fixtures
from .conftest import mock_api

NEW_TOKEN = "n" * 64


@pytest.fixture(autouse=True)
def no_poll_wait(monkeypatch):
    """Don't sleep between token polls; the attempt count is what matters."""
    monkeypatch.setattr(config_flow, "TOKEN_POLL_INTERVAL", 0)


@contextmanager
def login(**overrides):
    """Patch the magic link login calls; yields the mocks by method name."""
    methods = {
        "request_magic_link": {"return_value": "hash"},
        "get_token": {"return_value": NEW_TOKEN},
    }
    methods.update(overrides)
    with ExitStack() as stack:
        yield {
            name: stack.enter_context(patch.object(IndraApi, name, **kwargs))
            for name, kwargs in methods.items()
        }


@contextmanager
def setup_skipped():
    """Create entries without setting the integration up."""
    with patch("custom_components.indra.async_setup_entry", return_value=True):
        yield


async def _submit_email(hass: HomeAssistant) -> dict:
    """Start a user flow and submit the email; returns the next step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["step_id"] == "user"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": fixtures.EMAIL}
    )


async def _press_submit(hass: HomeAssistant, result: dict) -> dict:
    return await hass.config_entries.flow.async_configure(result["flow_id"], {})


# -- first login ---------------------------------------------------------------


async def test_user_flow_creates_entry(hass: HomeAssistant) -> None:
    with login(), mock_api(), setup_skipped():
        result = await _submit_email(hass)
        assert result["step_id"] == "verify"
        result = await _press_submit(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["email"] == fixtures.EMAIL
    assert result["data"][CONF_JWT_TOKEN] == NEW_TOKEN


async def test_login_uses_home_assistants_shared_web_session(hass: HomeAssistant) -> None:
    with login(), patch.object(config_flow, "IndraApi", wraps=IndraApi) as client:
        await _submit_email(hass)

    assert client.call_args.args[0] is async_get_clientsession(hass)


async def test_user_flow_cannot_connect(hass: HomeAssistant) -> None:
    with login(request_magic_link={"side_effect": IndraApiError("GET magic_link failed")}):
        result = await _submit_email(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_unexpected_error_requesting_link_shows_unknown_then_recovers(
    hass: HomeAssistant,
) -> None:
    with login(request_magic_link={"side_effect": RuntimeError("boom")}) as mocks:
        result = await _submit_email(hass)
        assert result["errors"] == {"base": "unknown"}

        mocks["request_magic_link"].side_effect = None
        mocks["request_magic_link"].return_value = "hash"
        with mock_api(), setup_skipped():
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"email": fixtures.EMAIL}
            )
            result = await _press_submit(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_account_already_configured_aborts(hass: HomeAssistant, config_entry) -> None:
    config_entry.add_to_hass(hass)
    with login() as mocks:
        result = await _submit_email(hass)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    mocks["request_magic_link"].assert_not_called()


async def test_the_email_form_asks_only_for_the_email(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    fields = [str(key) for key in result["data_schema"].schema]
    assert (fields, result["errors"]) == (["email"], {})


async def test_the_login_is_saved_with_the_key_and_email_the_link_was_sent_for(
    hass: HomeAssistant,
) -> None:
    sent_for = []

    def request(api: IndraApi) -> str:
        sent_for.append((api.email, api.mobile_key))
        return "hash"

    with (
        login(request_magic_link={"autospec": True, "side_effect": request}) as mocks,
        mock_api(),
        setup_skipped(),
    ):
        result = await _submit_email(hass)
        assert result["description_placeholders"] == {"email": fixtures.EMAIL}
        result = await _press_submit(hass, result)

    assert sent_for == [(fixtures.EMAIL, result["data"][CONF_MOBILE_KEY])]
    mocks["get_token"].assert_called_with("hash")


# -- waiting for the magic link to be clicked ----------------------------------


async def test_token_polling_rides_out_api_errors(hass: HomeAssistant) -> None:
    """A network blip while waiting for the click doesn't end the login."""
    poll_answers = [IndraApiError("GET token failed: Timeout"), None, NEW_TOKEN]
    with login(get_token={"side_effect": poll_answers}) as mocks, mock_api(), setup_skipped():
        result = await _press_submit(hass, await _submit_email(hass))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mocks["get_token"].call_count == len(poll_answers)


async def test_link_never_clicked_times_out_then_recovers(hass: HomeAssistant) -> None:
    with login(get_token={"return_value": None}) as mocks:
        result = await _press_submit(hass, await _submit_email(hass))
        assert result["step_id"] == "verify"
        assert result["errors"] == {"base": "auth_timeout"}
        assert mocks["get_token"].call_count == config_flow.TOKEN_POLL_ATTEMPTS

        mocks["get_token"].return_value = NEW_TOKEN
        with mock_api(), setup_skipped():
            result = await _press_submit(hass, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_unexpected_error_while_polling_shows_unknown(hass: HomeAssistant) -> None:
    """A bug is reported at once rather than silently waiting out the timeout."""
    with login(get_token={"side_effect": RuntimeError("boom")}) as mocks:
        result = await _press_submit(hass, await _submit_email(hass))
    assert result["errors"] == {"base": "unknown"}
    assert mocks["get_token"].call_count == 1


# -- checking the new login can see a charger ----------------------------------


async def test_account_with_no_chargers_shows_no_devices(hass: HomeAssistant) -> None:
    with login(), mock_api(get_devices={"return_value": []}):
        result = await _press_submit(hass, await _submit_email(hass))
    assert result["step_id"] == "verify"
    assert result["errors"] == {"base": "no_devices"}


async def test_charger_lookup_failure_shows_cannot_connect(hass: HomeAssistant) -> None:
    with login(), mock_api(get_devices={"side_effect": IndraApiError("GET devices failed")}):
        result = await _press_submit(hass, await _submit_email(hass))
    assert result["step_id"] == "verify"
    assert result["errors"] == {"base": "cannot_connect"}


# -- logging in again ------------------------------------------------------------


def _reauth_flows(hass: HomeAssistant) -> list:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_REAUTH
    ]


async def test_lapsed_token_at_startup_starts_reauth(
    hass: HomeAssistant, config_entry
) -> None:
    """Token invalid and Indra refuses to refresh it: ask to log in again."""
    with mock_api(
        validate_token={"return_value": False},
        refresh_token={"return_value": False},
    ):
        config_entry.add_to_hass(hass)
        assert not await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert len(_reauth_flows(hass)) == 1


async def test_refused_refresh_while_running_starts_reauth(
    hass: HomeAssistant, config_entry
) -> None:
    """A 401 that a refresh can't fix asks to log in again."""
    with mock_api() as mocks:
        config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        coordinator = config_entry.runtime_data.coordinator

        mocks["get_devices"].side_effect = IndraAuthError("expired")
        mocks["refresh_token"].return_value = False
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert coordinator.last_update_success is False
    assert len(_reauth_flows(hass)) == 1


async def test_reauth_flow_updates_token_and_reloads(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    old_key = config_entry.data[CONF_MOBILE_KEY]
    with login(), mock_api():
        result = await config_entry.start_reauth_flow(hass)
        assert (result["step_id"], result["errors"]) == ("reauth_confirm", {})
        assert result["description_placeholders"]["email"] == fixtures.EMAIL
        result = await _press_submit(hass, result)
        assert result["step_id"] == "verify"
        result = await _press_submit(hass, result)
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_JWT_TOKEN] == NEW_TOKEN
    assert config_entry.data[CONF_MOBILE_KEY] != old_key
    assert config_entry.data["email"] == fixtures.EMAIL
    assert config_entry.state is ConfigEntryState.LOADED
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_reauth_cannot_connect_shows_error(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    with login(request_magic_link={"side_effect": IndraApiError("GET magic_link failed")}):
        result = await config_entry.start_reauth_flow(hass)
        result = await _press_submit(hass, result)
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


# -- reconfiguring: a new login for the same account, while the old one works ----


async def test_reconfigure_replaces_the_login_and_reloads(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    old_key = config_entry.data[CONF_MOBILE_KEY]
    with login() as mocks, mock_api():
        result = await config_entry.start_reconfigure_flow(hass)
        assert (result["step_id"], result["errors"]) == ("reconfigure", {})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": fixtures.EMAIL}
        )
        assert result["step_id"] == "verify"
        result = await _press_submit(hass, result)
        await hass.async_block_till_done()
    assert (result["type"], result["reason"]) == (
        FlowResultType.ABORT,
        "reconfigure_successful",
    )
    mocks["request_magic_link"].assert_called_once()
    assert config_entry.data[CONF_JWT_TOKEN] == NEW_TOKEN
    assert config_entry.data[CONF_MOBILE_KEY] != old_key
    assert config_entry.data["email"] == fixtures.EMAIL
    assert config_entry.state is ConfigEntryState.LOADED
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_reconfigure_form_starts_at_the_accounts_email(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    suggested = next(
        key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key == "email"
    )
    assert suggested == fixtures.EMAIL


async def test_reconfigure_with_another_email_aborts_without_sending_a_link(
    hass: HomeAssistant, config_entry
) -> None:
    """A different email is a different account: add it as a new entry instead."""
    config_entry.add_to_hass(hass)
    old_data = dict(config_entry.data)
    with login() as mocks:
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "someone.else@example.com"}
        )
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "wrong_account")
    mocks["request_magic_link"].assert_not_called()
    assert dict(config_entry.data) == old_data


async def test_reconfigure_cannot_connect_shows_error_and_keeps_the_login(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    old_data = dict(config_entry.data)
    with login(request_magic_link={"side_effect": IndraApiError("GET magic_link failed")}):
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": fixtures.EMAIL}
        )
    assert (result["step_id"], result["errors"]) == (
        "reconfigure",
        {"base": "cannot_connect"},
    )
    assert dict(config_entry.data) == old_data


async def test_reconfigure_link_never_clicked_keeps_the_login(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    old_data = dict(config_entry.data)
    with login(get_token={"return_value": None}):
        result = await config_entry.start_reconfigure_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": fixtures.EMAIL}
        )
        result = await _press_submit(hass, result)
    assert result["errors"] == {"base": "auth_timeout"}
    assert dict(config_entry.data) == old_data


# -- options ----------------------------------------------------------------------


async def test_options_form_starts_at_the_current_interval(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["step_id"] == "init"
    default = next(
        key.default() for key in result["data_schema"].schema if key == CONF_SCAN_INTERVAL
    )
    assert default == DEFAULT_SCAN_INTERVAL


async def test_options_save_a_new_interval(hass: HomeAssistant, config_entry) -> None:
    config_entry.add_to_hass(hass)
    with setup_skipped():
        result = await hass.config_entries.options.async_init(config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_SCAN_INTERVAL: MAX_SCAN_INTERVAL}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options[CONF_SCAN_INTERVAL] == MAX_SCAN_INTERVAL


async def test_options_reject_an_interval_out_of_range(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_SCAN_INTERVAL: MAX_SCAN_INTERVAL + 1}
        )


async def test_options_form_starts_at_the_configured_interval(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={CONF_SCAN_INTERVAL: 120})
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    default = next(
        key.default() for key in result["data_schema"].schema if key == CONF_SCAN_INTERVAL
    )
    assert default == 120


async def test_options_reject_an_interval_below_the_minimum(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {CONF_SCAN_INTERVAL: MIN_SCAN_INTERVAL - 1}
        )


async def test_options_store_the_interval_as_whole_seconds(
    hass: HomeAssistant, config_entry
) -> None:
    config_entry.add_to_hass(hass)
    with setup_skipped():
        result = await hass.config_entries.options.async_init(config_entry.entry_id)
        await hass.config_entries.options.async_configure(result["flow_id"], {CONF_SCAN_INTERVAL: "45"})
    assert config_entry.options[CONF_SCAN_INTERVAL] == 45
