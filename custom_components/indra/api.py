"""Indra EV Charger API client for Home Assistant."""

import base64
import json
import logging
import math
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

import aiohttp

from .const import API_URL, REQUEST_TIMEOUT

_LOGGER = logging.getLogger(__name__)


_NOT_FOUND_STATUSES = (204, 404)

_BASE_HEADERS = {
    "User-Agent": "HomeAssistant/IndraIntegration",
    "Accept": "application/json",
    "Content-Type": "application/json",
}


def _uid(value: str) -> str:
    """Return ``value`` as a canonical UUID string, or raise ValueError.

    Ids are put into URL paths, so anything that isn't a UUID (a slash, a
    query string) is refused before a request is made.
    """
    return str(uuid.UUID(str(value)))


def _optional_query(name: str, value: str | None) -> dict[str, str] | None:
    """A one-item query string for an optional UUID parameter."""
    return None if value is None else {name: _uid(value)}


class IndraApiError(Exception):
    """Exception for Indra API errors."""


class IndraAuthError(IndraApiError):
    """Exception for authentication errors."""


@dataclass(frozen=True)
class _Response:
    """The status and body of an answered request.

    The body is read before the connection goes back to the pool, so it can
    be inspected after the request has finished.
    """

    status_code: int
    text: str

    def json(self) -> Any:
        """The body parsed as JSON; a body that is not JSON raises ValueError."""
        return json.loads(self.text)


class IndraApi:
    """Indra EV Charger API client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        mobile_key: str | None = None,
        jwt_token: str | None = None,
    ) -> None:
        """Initialize the API client on ``session``, which the caller owns."""
        self._session = session
        self.email = email
        self.mobile_key = mobile_key or str(uuid.uuid4())
        self.jwt_token = jwt_token

    def _headers(self) -> dict[str, str]:
        """Headers for the next request, with the current token if there is one."""
        if not self.jwt_token:
            return dict(_BASE_HEADERS)
        return {**_BASE_HEADERS, "Authorization": f"Bearer {self.jwt_token}"}

    async def _request(
        self,
        method: str,
        url: str,
        name: str,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> _Response:
        """Send a request with a timeout and read the whole answer.

        Without a timeout a request that never gets an answer stalls the
        coordinator update for good. Network errors and timeouts are raised
        as IndraApiError.

        ``name`` identifies the endpoint in error messages. The URL is left
        out on purpose: some URLs carry the account email and mobile key
        (the two halves of the magic link login), and aiohttp's own error
        text repeats the host, so only the error type is kept.

        ``json_body``, when given, is sent as the JSON request body.
        """
        try:
            async with self._session.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            ) as response:
                # errors="replace": a garbled body should fail as "not JSON"
                # where JSON is expected, not as a decoding error here.
                body = await response.text(errors="replace")
                return _Response(response.status, body)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IndraApiError(
                f"{method} {name} failed: {type(err).__name__}"
            ) from None

    async def _get_json(
        self, path: str, name: str, params: dict[str, str] | None = None
    ) -> Any | None:
        """GET a JSON resource, raising on any failure except "not there".

        Returns None for 204 and 404 (no such record, or no tariff set).
        A 401 raises IndraAuthError so the caller can refresh the token;
        anything else raises IndraApiError, so a server fault is never
        mistaken for an empty history.
        """
        response = await self._request("GET", f"{API_URL}{path}", name, params)
        if response.status_code in _NOT_FOUND_STATUSES:
            return None
        if response.status_code == 401:
            raise IndraAuthError("Authentication failed")
        if response.status_code != 200:
            raise IndraApiError(f"GET {name} returned HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError:
            raise IndraApiError(f"GET {name} returned a body that is not JSON") from None

    async def _command(
        self, method: str, url: str, name: str, ok_statuses: tuple[int, ...]
    ) -> bool:
        """Send a command. Returns False if Indra refuses it.

        A 401 raises IndraAuthError, and a command that cannot be sent or is
        not answered raises IndraApiError, so the caller can tell both from a
        refusal: after a timeout the charger may have carried it out.
        """
        response = await self._request(method, url, name)
        if response.status_code == 401:
            raise IndraAuthError("Authentication failed")
        return response.status_code in ok_statuses

    async def request_magic_link(self) -> str:
        """Request a magic link email. Returns hash for token polling."""
        url = f"{API_URL}/api/user/check/{self.email}/{self.mobile_key}/1"
        response = await self._request("GET", url, "magic_link")

        if response.status_code == 200:
            return response.text.strip().strip('"')
        raise IndraApiError(f"Failed to request magic link: {response.status_code}")

    async def get_token(self, hash_val: str) -> str | None:
        """Poll for JWT token after magic link verification."""
        url = f"{API_URL}/api/user/token/{self.email}/{self.mobile_key}/{hash_val}/1"
        response = await self._request("GET", url, "token")

        if response.status_code == 200:
            token = response.text.strip().strip('"')
            if len(token) > 50:
                self.jwt_token = token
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

    async def validate_token(self) -> bool:
        """Check if the current token is valid."""
        if not self.jwt_token:
            return False

        response = await self._request("GET", f"{API_URL}/api/authorize/validate", "validate_token")
        return response.status_code == 200

    async def refresh_token(self) -> bool:
        """Refresh the JWT token."""
        response = await self._request("GET", f"{API_URL}/api/authorize/refresh", "refresh_token")
        if response.status_code == 200:
            token = response.text.strip().strip('"')
            if len(token) > 50:
                self.jwt_token = token
                return True
        _LOGGER.warning(
            "Token refresh returned HTTP %s: %.200s",
            response.status_code,
            response.text,
        )
        return False

    async def get_devices(self) -> list[dict[str, Any]]:
        """Get list of devices."""
        response = await self._request("GET", f"{API_URL}/api/devices", "devices")
        if response.status_code == 200:
            devices: list[dict[str, Any]] = response.json()
            return devices
        elif response.status_code == 401:
            raise IndraAuthError("Authentication failed")
        raise IndraApiError(f"Failed to get devices: {response.status_code}")

    async def get_device_properties(self, device_uid: str) -> dict[str, Any]:
        """Get device properties/status."""
        response = await self._request("GET", f"{API_URL}/api/command/properties/{device_uid}", "device_properties")
        if response.status_code == 200:
            properties: dict[str, Any] = response.json()
            return properties
        elif response.status_code == 401:
            raise IndraAuthError("Authentication failed")
        return {}

    async def get_telemetry(self, location_uid: str) -> dict[str, Any]:
        """Get latest telemetry data."""
        response = await self._request(
            "GET", f"{API_URL}/api/v1/installations/{location_uid}/telemetry/latest", "telemetry"
        )
        if response.status_code == 200:
            telemetry: dict[str, Any] = response.json()
            return telemetry
        return {}

    async def start_boost(self, device_uid: str) -> bool:
        """Start boost charging."""
        return await self._command("POST", f"{API_URL}/api/command/boost/start/{device_uid}", "boost_start", (200, 202))

    async def stop_boost(self, device_uid: str) -> bool:
        """Stop boost charging."""
        return await self._command("POST", f"{API_URL}/api/command/boost/stop/{device_uid}", "boost_stop", (200, 202))

    async def enable_solar(self, device_uid: str) -> bool:
        """Enable solar matching."""
        return await self._command("PUT", f"{API_URL}/api/devices/{device_uid}/solar/enable", "solar_enable", (200,))

    async def disable_solar(self, device_uid: str) -> bool:
        """Disable solar matching."""
        return await self._command("PUT", f"{API_URL}/api/devices/{device_uid}/solar/disable", "solar_disable", (200,))

    async def get_solar_status(self, device_uid: str) -> dict[str, Any]:
        """Get solar status."""
        response = await self._request("GET", f"{API_URL}/api/devices/{device_uid}/solar", "solar_status")
        if response.status_code == 200:
            solar: dict[str, Any] = response.json()
            return solar
        return {}

    async def lock_charger(self, device_uid: str) -> bool:
        """Lock the charger."""
        # Note: Lock endpoint doesn't have /api/ prefix
        return await self._command("PUT", f"{API_URL}/lock/{device_uid}", "lock", (200,))

    async def unlock_charger(self, device_uid: str) -> bool:
        """Unlock the charger."""
        # Note: Unlock endpoint doesn't have /api/ prefix
        return await self._command("PUT", f"{API_URL}/unlock/{device_uid}", "unlock", (200,))

    # -- commands on the charging session in progress ---------------------------

    INTERRUPT_MODES = ("idle", "charge", "discharge", "exportmatch", "loadmatch", "clear")
    # The modes whose request body (TransactionLimitChargingRequest) requires
    # limitAmps; the others take no body at all.
    INTERRUPT_MODES_WITH_LIMIT = frozenset({"charge", "discharge"})
    _SESSION_COMMAND_OK_STATUSES = (200, 202)

    async def pause_transaction(self, transaction_uid: str) -> bool:
        """Pause a charging session. True if the API accepted the command."""
        url = f"{API_URL}/api/transactions/{_uid(transaction_uid)}/pause"
        return await self._session_command("POST", url, "pause_transaction")

    async def resume_transaction(self, transaction_uid: str) -> bool:
        """Resume a paused charging session. True if the API accepted it."""
        url = f"{API_URL}/api/transactions/{_uid(transaction_uid)}/resume"
        return await self._session_command("POST", url, "resume_transaction")

    async def interrupt_transaction(
        self, transaction_uid: str, mode: str, limit: float | None = None
    ) -> bool:
        """Switch a charging session to another mode until cleared.

        ``limit`` (amps) is required for charge and discharge and refused for
        every other mode. Bad input raises ValueError before any request.
        """
        uid = _uid(transaction_uid)
        if mode not in self.INTERRUPT_MODES:
            raise ValueError(f"Unknown interrupt mode: {mode!r}")
        body = self._interrupt_body(mode, limit)
        # One route per mode, spelled out as the swagger lists them, so every
        # URL this can send is one the swagger defines.
        routes = {
            "idle": ("POST", f"{API_URL}/api/transactions/{uid}/interrupt/idle"),
            "charge": ("POST", f"{API_URL}/api/transactions/{uid}/interrupt/charge"),
            "discharge": ("POST", f"{API_URL}/api/transactions/{uid}/interrupt/discharge"),
            "exportmatch": ("POST", f"{API_URL}/api/transactions/{uid}/interrupt/exportmatch"),
            "loadmatch": ("POST", f"{API_URL}/api/transactions/{uid}/interrupt/loadmatch"),
            "clear": ("POST", f"{API_URL}/api/transactions/{uid}/interrupt/clear"),
        }
        method, url = routes[mode]
        return await self._session_command(method, url, f"interrupt_{mode}", body)

    @classmethod
    def _interrupt_body(cls, mode: str, limit: float | None) -> dict[str, float] | None:
        """The request body the swagger defines for ``mode``, validated."""
        if mode not in cls.INTERRUPT_MODES_WITH_LIMIT:
            if limit is not None:
                raise ValueError(f"Interrupt mode {mode!r} takes no limit")
            return None
        if (
            isinstance(limit, bool)
            or not isinstance(limit, (int, float))
            or not math.isfinite(limit)
            or limit <= 0
        ):
            raise ValueError(f"Interrupt mode {mode!r} needs a positive limit in amps")
        return {"limitAmps": float(limit)}

    async def _session_command(
        self, method: str, url: str, name: str, body: dict[str, Any] | None = None
    ) -> bool:
        """Send a session command: True on 200/202, False if refused or unsent.

        As with the charger switches' commands, a 401 raises IndraAuthError.
        """
        try:
            response = await self._request(method, url, name, json_body=body)
        except IndraApiError as err:
            _LOGGER.warning("%s", err)
            return False
        if response.status_code == 401:
            raise IndraAuthError("Authentication failed")
        return response.status_code in self._SESSION_COMMAND_OK_STATUSES

    async def get_schedules(self) -> list[dict[str, Any]]:
        """Get charging schedules."""
        response = await self._request("GET", f"{API_URL}/api/schedules", "schedules")
        if response.status_code == 200:
            schedules: list[dict[str, Any]] = response.json()
            return schedules
        return []

    async def get_device_telemetry(self, device_uid: str) -> dict[str, Any]:
        """Get device telemetry data (power, current, voltage, etc.)."""
        response = await self._request(
            "GET", f"{API_URL}/api/telemetry/devices/{device_uid}/latest", "device_telemetry"
        )
        if response.status_code == 200:
            device_telemetry: dict[str, Any] = response.json()
            return device_telemetry
        return {}

    async def get_current_transaction(self, device_uid: str) -> dict[str, Any] | None:
        """Get the current/most recent charging transaction."""
        response = await self._request("GET", f"{API_URL}/api/reports/transactions/latest", "transactions")
        if response.status_code == 200:
            transactions: list[dict[str, Any]] = response.json()
            # Find transaction for this device that's still active (no end time or recent)
            for txn in transactions:
                if txn.get("deviceUId") == device_uid:
                    return txn
        return None

    # -- charging history and reports (read-only) ----------------------------

    async def get_transaction_index(
        self, year: int, month: int, vehicle_uid: str | None = None
    ) -> list[dict[str, Any]]:
        """List the sessions started in a month: ``[{id, localStartDate}]``."""
        date(year, month, 1)  # raises ValueError for an impossible month
        result = await self._get_json(
            f"/api/reports/transactions/index/{year}/{month}",
            "transaction_index",
            _optional_query("vehicleUId", vehicle_uid),
        )
        return result or []

    async def get_transaction(self, transaction_id: str) -> dict[str, Any] | None:
        """One session: start, end, totals, subTotals, chargeOwner, events."""
        return await self._get_json(
            f"/api/reports/transactions/{_uid(transaction_id)}", "transaction"
        )

    async def get_transaction_telemetry(self, transaction_id: str) -> list[dict[str, Any]]:
        """Power samples for one session: ``[{time, powerKw, tariffRateType}]``."""
        result = await self._get_json(
            f"/api/reports/transactions/{_uid(transaction_id)}/telemetry",
            "transaction_telemetry",
        )
        return result or []

    async def get_daily_report(self, day: date) -> dict[str, Any] | None:
        """Energy totals for one day."""
        return await self._get_json(
            f"/api/reports/daily/{day.year}/{day.month}/{day.day}", "daily_report"
        )

    async def get_weekly_report(self, year: int, week: int) -> dict[str, Any] | None:
        """Energy totals for an ISO week, with a report per day."""
        date.fromisocalendar(year, week, 1)  # raises ValueError for a bad week
        return await self._get_json(f"/api/reports/weekly/{year}/{week}", "weekly_report")

    async def get_monthly_report(self, year: int, month: int) -> dict[str, Any] | None:
        """Energy totals for a month, with a report per day."""
        date(year, month, 1)  # raises ValueError for an impossible month
        return await self._get_json(f"/api/reports/monthly/{year}/{month}", "monthly_report")

    # -- tariffs (read-only) ----------------------------------------------------

    async def get_device_tariff(self, device_uid: str) -> dict[str, Any] | None:
        """The tariff set on a charger, or None if none is set."""
        return await self._get_json(f"/api/devices/{_uid(device_uid)}/tariff", "device_tariff")

    async def get_suppliers(self) -> list[dict[str, Any]]:
        """Electricity suppliers Indra knows about."""
        return await self._get_json("/api/suppliers", "suppliers") or []

    async def get_supplier_tariffs(
        self, supplier_uid: str, location_uid: str | None = None
    ) -> list[dict[str, Any]]:
        """A supplier's tariffs: ``[{tariffUid, tariffName}]``."""
        result = await self._get_json(
            f"/api/suppliers/{_uid(supplier_uid)}/tariffs",
            "supplier_tariffs",
            _optional_query("locationUId", location_uid),
        )
        return result or []

    async def get_tariff(self, tariff_uid: str) -> dict[str, Any] | None:
        """One tariff with its rates."""
        return await self._get_json(f"/api/tariffs/{_uid(tariff_uid)}", "tariff")

    # -- live transaction state (read-only) -------------------------------------

    async def get_active_transaction(
        self, device_uid: str, vehicle_uid: str
    ) -> dict[str, Any] | None:
        """State of the session in progress for a charger and vehicle."""
        return await self._get_json(
            f"/api/transactions/{_uid(device_uid)}/{_uid(vehicle_uid)}/active",
            "active_transaction",
        )

    async def get_active_transactions(self) -> list[dict[str, Any]]:
        """Every session in progress on the account, with pause/interrupt state."""
        return await self._get_json("/api/v1/transactions/active", "active_transactions") or []

    async def get_rightcharge_integration(self) -> dict[str, Any] | None:
        """Whether the Rightcharge integration is active: ``{active}``."""
        return await self._get_json("/api/v1/integration/rightcharge", "rightcharge")

    # -- account, device and integration details (read-only) --------------------

    async def get_accounts(self) -> list[dict[str, Any]]:
        """Accounts the login can see, with their locations."""
        return await self._get_json("/api/accounts", "accounts") or []

    async def get_permissions(self) -> list[str]:
        """Permission names granted to the current token."""
        return await self._get_json("/api/authorize/permissions", "permissions") or []

    async def get_connection_method(self, device_uid: str) -> dict[str, Any] | None:
        """How a charger reaches Indra: ``{connectionMethod}``."""
        return await self._get_json(
            f"/api/devices/{_uid(device_uid)}/connection-method", "connection_method"
        )

    async def get_mobiles(self) -> list[dict[str, Any]]:
        """Phones registered on the account for notifications."""
        return await self._get_json("/api/mobile", "mobiles") or []

    async def get_notification_settings(self) -> dict[str, Any] | None:
        """Which notifications the account has turned on."""
        return await self._get_json("/api/notification/settings", "notification_settings")

    async def get_available_notification_settings(self) -> list[dict[str, Any]]:
        """Every notification the account could turn on."""
        result = await self._get_json(
            "/api/notification/availablesettings", "available_notification_settings"
        )
        return result or []

    async def get_notification_schedule(self) -> dict[str, Any] | None:
        """The quiet hours set for notifications."""
        return await self._get_json(
            "/api/notification/settings/schedule", "notification_schedule"
        )

    async def get_vehicles(self) -> list[dict[str, Any]]:
        """Vehicles on the account."""
        return await self._get_json("/api/vehicles", "vehicles") or []

    async def get_account_integrations(self, account_id: str) -> dict[str, Any] | None:
        """First page of an account's third-party integrations."""
        return await self._get_json(
            f"/api/v1/accounts/{_uid(account_id)}/integrations", "account_integrations"
        )

    async def get_account_integration(
        self, account_id: str, integration_id: str
    ) -> dict[str, Any] | None:
        """One of an account's third-party integrations."""
        return await self._get_json(
            f"/api/v1/accounts/{_uid(account_id)}/integrations/{_uid(integration_id)}",
            "account_integration",
        )

    async def get_rewards(self, account_id: str) -> dict[str, Any] | None:
        """Rewards available to an account."""
        return await self._get_json(f"/api/v1/accounts/{_uid(account_id)}/rewards", "rewards")

    async def get_reward_activity(self, account_id: str) -> dict[str, Any] | None:
        """First page of an account's reward activity."""
        return await self._get_json(
            f"/api/v1/accounts/{_uid(account_id)}/rewards/activity", "reward_activity"
        )

    async def get_apps(self) -> dict[str, Any] | None:
        """Indra apps and their versions."""
        return await self._get_json("/api/v1/apps", "apps")

    async def get_device_schedules(self, device_uid: str) -> dict[str, Any] | None:
        """A charger's schedules, from the v1 endpoint."""
        return await self._get_json(
            f"/api/v1/devices/{_uid(device_uid)}/schedules", "device_schedules"
        )

    async def get_feed(self) -> dict[str, Any] | None:
        """News items Indra shows in its app."""
        return await self._get_json("/api/v1/feed", "feed")

    async def get_firmware(self, device_uid: str) -> dict[str, Any] | None:
        """Installed and latest firmware for a charger."""
        return await self._get_json(f"/api/v1/devices/{_uid(device_uid)}/firmware", "firmware")

    async def get_installation(self, installation_uid: str) -> dict[str, Any] | None:
        """An installation's state, settings and installer notes."""
        return await self._get_json(
            f"/api/v1/installations/{_uid(installation_uid)}", "installation"
        )

    async def get_installation_options(self, installation_uid: str) -> list[dict[str, Any]]:
        """Settings an installer can choose for an installation."""
        result = await self._get_json(
            f"/api/v1/installations/{_uid(installation_uid)}/options",
            "installation_options",
        )
        return result or []

    async def get_v2h_active_schedule(self, device_uid: str) -> dict[str, Any] | None:
        """The vehicle-to-home trial schedule active on a charger."""
        return await self._get_json(
            f"/api/trials/v2h/devices/{_uid(device_uid)}/schedules/active",
            "v2h_active_schedule",
        )

    async def get_v2h_schedule_presets(self) -> list[dict[str, Any]]:
        """Preset schedules offered in the vehicle-to-home trial."""
        result = await self._get_json("/api/trials/v2h/schedules/presets", "v2h_presets")
        return result or []

    async def get_mina_integration(self) -> dict[str, Any] | None:
        """Whether the Mina integration is active."""
        return await self._get_json("/api/v1/integration/mina", "mina")

    async def get_mina_device(self) -> dict[str, Any] | None:
        """The charger confirmed for the Mina integration."""
        return await self._get_json("/api/v1/integration/mina/device", "mina_device")

    async def get_paua_integration(self) -> dict[str, Any] | None:
        """Whether the Paua integration is active."""
        return await self._get_json("/api/v1/integration/paua", "paua")

    async def get_paua_device(self) -> dict[str, Any] | None:
        """The charger confirmed for the Paua integration."""
        return await self._get_json("/api/v1/integration/paua/device", "paua_device")

    async def get_rightcharge_device(self) -> dict[str, Any] | None:
        """The charger confirmed for the Rightcharge integration."""
        return await self._get_json(
            "/api/v1/integration/rightcharge/device", "rightcharge_device"
        )

    async def get_tmc_integration(self) -> dict[str, Any] | None:
        """Whether the TMC integration is active."""
        return await self._get_json("/api/v1/integration/tmc", "tmc")

    async def get_tmc_device(self) -> dict[str, Any] | None:
        """The charger confirmed for the TMC integration."""
        return await self._get_json("/api/v1/integration/tmc/device", "tmc_device")

    async def get_device_telemetry_range(
        self, device_uid: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        """A charger's telemetry samples between two aware datetimes."""
        start_text, end_text = self._utc_path_time(start), self._utc_path_time(end)
        if start > end:
            raise ValueError("start must not be after end")
        result = await self._get_json(
            f"/api/telemetry/devices/{_uid(device_uid)}/{start_text}/{end_text}",
            "device_telemetry_range",
        )
        return result or []

    _UTC_PATH_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

    @classmethod
    def _utc_path_time(cls, moment: datetime) -> str:
        """An aware datetime as ``2026-07-01T00:00:00Z`` for a URL path segment.

        Naive times are refused: Indra stores UTC, and guessing a zone would
        shift the window by the UTC offset without any error. Fractions of a
        second are dropped so the segment stays one fixed shape.
        """
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("telemetry times must be timezone-aware")
        return moment.astimezone(timezone.utc).strftime(cls._UTC_PATH_TIME_FORMAT)
