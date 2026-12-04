"""Tests for the config flow: first login and logging in again (reauth)."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.indra.api import IndraApi, IndraApiError, IndraAuthError
from custom_components.indra.const import CONF_JWT_TOKEN, CONF_MOBILE_KEY, DOMAIN

from . import fixtures
from .conftest import mock_api

NEW_TOKEN = "n" * 64


def _login(**overrides):
    """Patch the magic link login calls."""
    methods = {
        "request_magic_link": {"return_value": "hash"},
        "get_token": {"return_value": NEW_TOKEN},
    }
    methods.update(overrides)
    return [patch.object(IndraApi, name, **kw) for name, kw in methods.items()]


async def test_user_flow_creates_entry(hass: HomeAssistant) -> None:
    patches = _login()
    for p in patches:
        p.start()
    try:
        with mock_api(), patch(
            "custom_components.indra.async_setup_entry", return_value=True
        ):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            assert result["step_id"] == "user"
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"email": fixtures.EMAIL}
            )
            assert result["step_id"] == "verify"
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {}
            )
    finally:
        for p in patches:
            p.stop()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["email"] == fixtures.EMAIL
    assert result["data"][CONF_JWT_TOKEN] == NEW_TOKEN


async def test_user_flow_cannot_connect(hass: HomeAssistant) -> None:
    patches = _login(request_magic_link={"side_effect": IndraApiError("GET magic_link failed")})
    for p in patches:
        p.start()
    try:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": fixtures.EMAIL}
        )
    finally:
        for p in patches:
            p.stop()
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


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
        coordinator = hass.data[DOMAIN][config_entry.entry_id]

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
    patches = _login()
    for p in patches:
        p.start()
    try:
        with mock_api():
            result = await config_entry.start_reauth_flow(hass)
            assert result["step_id"] == "reauth_confirm"
            assert result["description_placeholders"] == {"email": fixtures.EMAIL}
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {}
            )
            assert result["step_id"] == "verify"
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {}
            )
            await hass.async_block_till_done()
    finally:
        for p in patches:
            p.stop()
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
    patches = _login(request_magic_link={"side_effect": IndraApiError("GET magic_link failed")})
    for p in patches:
        p.start()
    try:
        result = await config_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {}
        )
    finally:
        for p in patches:
            p.stop()
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}
