"""Config flow for Indra EV Charger integration."""

import asyncio
import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult
from homeassistant.const import CONF_EMAIL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import IndraApi, IndraApiError
from .const import (
    DOMAIN,
    CONF_MOBILE_KEY,
    CONF_JWT_TOKEN,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    MAX_SCAN_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

# How long to wait for the magic link to be clicked: Indra is polled for the
# token TOKEN_POLL_ATTEMPTS times, TOKEN_POLL_INTERVAL seconds apart (60 s).
TOKEN_POLL_ATTEMPTS = 30
TOKEN_POLL_INTERVAL = 2

STEP_USER_DATA_SCHEMA = vol.Schema({
    vol.Required(CONF_EMAIL): str,
})


class IndraConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Indra EV Charger."""

    VERSION = 1

    # Set by _request_magic_link, which every path to the verify step runs.
    _api: IndraApi

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._email: str = ""
        self._mobile_key: str = ""
        self._hash: str = ""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step - email entry."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._email = user_input[CONF_EMAIL]

            # Check if already configured
            await self.async_set_unique_id(self._email)
            self._abort_if_unique_id_configured()

            errors = await self._request_magic_link()
            if not errors:
                return await self.async_step_verify()

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauth when the stored token has lapsed and can't be refreshed."""
        self._email = entry_data[CONF_EMAIL]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm, then send a new magic link to the account's email."""
        errors: dict[str, str] = {}

        if user_input is not None:
            errors = await self._request_magic_link()
            if not errors:
                return await self.async_step_verify()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"email": self._email},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in again with a new magic link while the current login still works.

        The email is asked for so the user can see which account this is, but
        it must be the account's own: a different email is a different account
        and belongs in a new entry, so it aborts before any link is sent.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            self._email = user_input[CONF_EMAIL]
            await self.async_set_unique_id(self._email)
            self._abort_if_unique_id_mismatch(reason="wrong_account")

            errors = await self._request_magic_link()
            if not errors:
                return await self.async_step_verify()

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                STEP_USER_DATA_SCHEMA, {CONF_EMAIL: entry.data[CONF_EMAIL]}
            ),
            errors=errors,
        )

    async def _request_magic_link(self) -> dict[str, str]:
        """Ask Indra to email a magic link for self._email.

        Uses a new mobile key each time, as the app does on a fresh login.
        Returns form errors, empty on success.
        """
        self._api = IndraApi(async_get_clientsession(self.hass), self._email)
        self._mobile_key = self._api.mobile_key
        try:
            self._hash = await self._api.request_magic_link()
        except IndraApiError as err:
            _LOGGER.error("Failed to request magic link: %s", err)
            return {"base": "cannot_connect"}
        except Exception:
            _LOGGER.exception("Unexpected error requesting magic link")
            return {"base": "unknown"}
        return {}

    async def async_step_verify(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Wait for the magic link to be clicked, then save the login."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                token = await self._async_poll_token()
            except Exception:  # noqa: BLE001 - shown as "unknown", not lost
                _LOGGER.exception("Unexpected error waiting for the magic link")
                errors["base"] = "unknown"
            else:
                if token is None:
                    errors["base"] = "auth_timeout"
                elif device_error := await self._async_check_devices():
                    errors["base"] = device_error
                else:
                    return self._async_save_login(token)

        return self.async_show_form(
            step_id="verify",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"email": self._email},
        )

    async def _async_poll_token(self) -> str | None:
        """Poll Indra until the link is clicked; None if it never is.

        An API error is a missed poll (the link may be clicked from a phone
        on a flaky connection), so it is logged and polling goes on.
        """
        for _ in range(TOKEN_POLL_ATTEMPTS):
            try:
                token = await self._api.get_token(self._hash)
            except IndraApiError as err:
                _LOGGER.debug("Token poll failed, retrying: %s", err)
            else:
                if token:
                    return token
            await asyncio.sleep(TOKEN_POLL_INTERVAL)
        return None

    async def _async_check_devices(self) -> str:
        """Check the new login can see a charger. Returns a form error or ""."""
        try:
            devices = await self._api.get_devices()
        except IndraApiError:
            return "cannot_connect"
        return "" if devices else "no_devices"

    def _async_save_login(self, token: str) -> ConfigFlowResult:
        """Create the entry, or update it and reload when logging in again."""
        login = {CONF_MOBILE_KEY: self._mobile_key, CONF_JWT_TOKEN: token}
        if self.source == config_entries.SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(),
                data_updates=login,
                reason="reauth_successful",
            )
        if self.source == config_entries.SOURCE_RECONFIGURE:
            return self.async_update_reload_and_abort(
                self._get_reconfigure_entry(),
                data_updates=login,
                reason="reconfigure_successful",
            )
        return self.async_create_entry(
            title=f"Indra Charger ({self._email})",
            data={CONF_EMAIL: self._email, **login},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> "IndraOptionsFlowHandler":
        """Get the options flow for this handler."""
        return IndraOptionsFlowHandler()


class IndraOptionsFlowHandler(config_entries.OptionsFlow):
    """Handle options flow for Indra EV Charger."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=current_interval,
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL),
                ),
            }),
        )
