"""Indra EV Charger API client for Home Assistant."""

import base64
import json
import logging
import uuid
from datetime import datetime, timezone
import requests
from typing import Any

from .const import API_URL, REQUEST_TIMEOUT

_LOGGER = logging.getLogger(__name__)


class IndraApiError(Exception):
    """Exception for Indra API errors."""


class IndraAuthError(IndraApiError):
    """Exception for authentication errors."""


def _is_temporary(status: int) -> bool:
    """Whether an HTTP status says "try again later", not "no".

    Server errors, timeouts at a proxy and rate limiting don't mean the
    login was refused, so they mustn't send the user through a new magic
    link login. Other 4xx answers (401, 403, 400 ...) are taken as a refusal.
    """
    return status >= 500 or status in (408, 429)


class IndraApi:
    """Indra EV Charger API client."""

    def __init__(self, email: str, mobile_key: str = None, jwt_token: str = None):
        """Initialize the API client."""
        self.email = email
        self.mobile_key = mobile_key or str(uuid.uuid4())
        self.jwt_token = jwt_token
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": "HomeAssistant/IndraIntegration",
            "Accept": "application/json",
            "Content-Type": "application/json",
        })
        if jwt_token:
            self._session.headers["Authorization"] = f"Bearer {jwt_token}"

    def _request(self, method: str, url: str, name: str) -> requests.Response:
        """Send a request with a timeout.

        Without a timeout a request that never gets an answer blocks its
        executor thread, and with it the coordinator update, for good.
        Network errors and timeouts are raised as IndraApiError.

        ``name`` identifies the endpoint in error messages. The URL is left
        out on purpose: some URLs carry the account email and mobile key
        (the two halves of the magic link login), and requests' own error
        text repeats the URL, so only the error type is kept.
        """
        try:
            return self._session.request(method, url, timeout=REQUEST_TIMEOUT)
        except requests.RequestException as err:
            raise IndraApiError(
                f"{method} {name} failed: {type(err).__name__}"
            ) from None

    def _command(
        self, method: str, url: str, name: str, ok_statuses: tuple[int, ...]
    ) -> bool:
        """Send a command. Returns False if it fails or can't be sent."""
        try:
            response = self._request(method, url, name)
        except IndraApiError as err:
            _LOGGER.warning("%s", err)
            return False
        return response.status_code in ok_statuses

    def request_magic_link(self) -> str:
        """Request a magic link email. Returns hash for token polling."""
        url = f"{API_URL}/api/user/check/{self.email}/{self.mobile_key}/1"
        response = self._request("GET", url, "magic_link")

        if response.status_code == 200:
            return response.text.strip().strip('"')
        raise IndraApiError(f"Failed to request magic link: {response.status_code}")

    def get_token(self, hash_val: str) -> str | None:
        """Poll for JWT token after magic link verification."""
        url = f"{API_URL}/api/user/token/{self.email}/{self.mobile_key}/{hash_val}/1"
        response = self._request("GET", url, "token")

        if response.status_code == 200:
            token = response.text.strip().strip('"')
            if len(token) > 50:
                self.jwt_token = token
                self._session.headers["Authorization"] = f"Bearer {token}"
                return token
        return None

    def token_expiry(self) -> datetime | None:
        """Return when the current token expires, from its "exp" claim.

        Only reads the claim; the signature isn't checked. Returns None if
        there's no token or it can't be read.
        """
        if not self.jwt_token:
            return None
        try:
            payload = self.jwt_token.split(".")[1]
            payload += "=" * (-len(payload) % 4)
            claims = json.loads(base64.urlsafe_b64decode(payload))
            return datetime.fromtimestamp(int(claims["exp"]), tz=timezone.utc)
        except (IndexError, KeyError, TypeError, ValueError):
            return None

    def validate_token(self) -> bool:
        """Check if the current token is valid.

        Returns False if Indra rejects the token. Raises IndraApiError if
        Indra can't answer (server error, rate limit, network failure), so a
        short outage is retried rather than treated as an expired login.
        """
        if not self.jwt_token:
            return False

        response = self._request("GET", f"{API_URL}/api/authorize/validate", "validate_token")
        if _is_temporary(response.status_code):
            raise IndraApiError(f"Failed to validate token: {response.status_code}")
        return response.status_code == 200

    def refresh_token(self) -> bool:
        """Refresh the JWT token.

        Returns False if Indra refuses to renew it. Raises IndraApiError if
        Indra can't answer, as validate_token does.
        """
        response = self._request("GET", f"{API_URL}/api/authorize/refresh", "refresh_token")
        if _is_temporary(response.status_code):
            raise IndraApiError(f"Failed to refresh token: {response.status_code}")
        if response.status_code == 200:
            token = response.text.strip().strip('"')
            if len(token) > 50:
                self.jwt_token = token
                self._session.headers["Authorization"] = f"Bearer {token}"
                return True
        _LOGGER.warning(
            "Token refresh returned HTTP %s: %.200s",
            response.status_code,
            response.text,
        )
        return False

    def get_devices(self) -> list[dict[str, Any]]:
        """Get list of devices."""
        response = self._request("GET", f"{API_URL}/api/devices", "devices")
        if response.status_code == 200:
            return response.json()
        elif response.status_code == 401:
            raise IndraAuthError("Authentication failed")
        raise IndraApiError(f"Failed to get devices: {response.status_code}")

    def get_device_properties(self, device_uid: str) -> dict[str, Any]:
        """Get device properties/status."""
        response = self._request("GET", f"{API_URL}/api/command/properties/{device_uid}", "device_properties")
        if response.status_code == 200:
            return response.json()
        elif response.status_code == 401:
            raise IndraAuthError("Authentication failed")
        if _is_temporary(response.status_code):
            # An empty dict would read as "cable connected" (no cableState),
            # so fail the poll instead of inventing a state.
            raise IndraApiError(f"Failed to get device properties: {response.status_code}")
        return {}

    def get_telemetry(self, location_uid: str) -> dict[str, Any]:
        """Get latest telemetry data."""
        response = self._request(
            "GET", f"{API_URL}/api/v1/installations/{location_uid}/telemetry/latest", "telemetry"
        )
        if response.status_code == 200:
            return response.json()
        return {}

    def start_boost(self, device_uid: str) -> bool:
        """Start boost charging."""
        return self._command("POST", f"{API_URL}/api/command/boost/start/{device_uid}", "boost_start", (200, 202))

    def stop_boost(self, device_uid: str) -> bool:
        """Stop boost charging."""
        return self._command("POST", f"{API_URL}/api/command/boost/stop/{device_uid}", "boost_stop", (200, 202))

    def enable_solar(self, device_uid: str) -> bool:
        """Enable solar matching."""
        return self._command("PUT", f"{API_URL}/api/devices/{device_uid}/solar/enable", "solar_enable", (200,))

    def disable_solar(self, device_uid: str) -> bool:
        """Disable solar matching."""
        return self._command("PUT", f"{API_URL}/api/devices/{device_uid}/solar/disable", "solar_disable", (200,))

    def get_solar_status(self, device_uid: str) -> dict[str, Any]:
        """Get solar status."""
        response = self._request("GET", f"{API_URL}/api/devices/{device_uid}/solar", "solar_status")
        if response.status_code == 200:
            return response.json()
        return {}

    def lock_charger(self, device_uid: str) -> bool:
        """Lock the charger."""
        # Note: Lock endpoint doesn't have /api/ prefix
        return self._command("PUT", f"{API_URL}/lock/{device_uid}", "lock", (200,))

    def unlock_charger(self, device_uid: str) -> bool:
        """Unlock the charger."""
        # Note: Unlock endpoint doesn't have /api/ prefix
        return self._command("PUT", f"{API_URL}/unlock/{device_uid}", "unlock", (200,))

    def get_schedules(self) -> list[dict[str, Any]]:
        """Get charging schedules."""
        response = self._request("GET", f"{API_URL}/api/schedules", "schedules")
        if response.status_code == 200:
            return response.json()
        return []

    def get_device_telemetry(self, device_uid: str) -> dict[str, Any]:
        """Get device telemetry data (power, current, voltage, etc.)."""
        response = self._request(
            "GET", f"{API_URL}/api/telemetry/devices/{device_uid}/latest", "device_telemetry"
        )
        if response.status_code == 200:
            return response.json()
        return {}

    def get_current_transaction(self, device_uid: str) -> dict[str, Any] | None:
        """Get the current/most recent charging transaction."""
        response = self._request("GET", f"{API_URL}/api/reports/transactions/latest", "transactions")
        if response.status_code == 200:
            transactions = response.json()
            # Find transaction for this device that's still active (no end time or recent)
            for txn in transactions:
                if txn.get("deviceUId") == device_uid:
                    return txn
        return None
