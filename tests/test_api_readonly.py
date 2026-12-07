"""Tests for the read-only account, device and integration endpoints.

Real HTTP against the local stub server in conftest.py; no live API.
"""

from datetime import UTC, datetime, timedelta, timezone, tzinfo

import pytest

from custom_components.indra.api import IndraApi, IndraApiError, IndraAuthError

TOKEN = "t" * 64
DEVICE = "3f1c2a9e-0000-4000-8000-00000000d001"
ACCOUNT = "3f1c2a9e-0000-4000-8000-00000000a0c1"
INTEGRATION = "3f1c2a9e-0000-4000-8000-00000000a1b1"
INSTALLATION = "3f1c2a9e-0000-4000-8000-00000000c001"


def _api() -> IndraApi:
    return IndraApi("user@example.com", mobile_key="mk", jwt_token=TOKEN)


# (call, path, body): every read-only GET with the shape the swagger promises.
READS = [
    (lambda a: a.get_accounts(), "/api/accounts", [{"accountUId": ACCOUNT, "active": True}]),
    (lambda a: a.get_permissions(), "/api/authorize/permissions", ["device.read"]),
    (lambda a: a.get_connection_method(DEVICE), f"/api/devices/{DEVICE}/connection-method", {"connectionMethod": "wifi"}),
    (lambda a: a.get_mobiles(), "/api/mobile", [{"os": 1}]),
    (lambda a: a.get_notification_settings(), "/api/notification/settings", {"settings": []}),
    (lambda a: a.get_available_notification_settings(), "/api/notification/availablesettings", [{"key": "chargeComplete"}]),
    (lambda a: a.get_notification_schedule(), "/api/notification/settings/schedule", {"enabled": False}),
    (lambda a: a.get_vehicles(), "/api/vehicles", [{"vehicleUId": INTEGRATION}]),
    (lambda a: a.get_account_integrations(ACCOUNT), f"/api/v1/accounts/{ACCOUNT}/integrations", {"items": []}),
    (lambda a: a.get_account_integration(ACCOUNT, INTEGRATION), f"/api/v1/accounts/{ACCOUNT}/integrations/{INTEGRATION}", {"id": INTEGRATION}),
    (lambda a: a.get_rewards(ACCOUNT), f"/api/v1/accounts/{ACCOUNT}/rewards", {"items": []}),
    (lambda a: a.get_reward_activity(ACCOUNT), f"/api/v1/accounts/{ACCOUNT}/rewards/activity", {"items": []}),
    (lambda a: a.get_apps(), "/api/v1/apps", {"items": []}),
    (lambda a: a.get_device_schedules(DEVICE), f"/api/v1/devices/{DEVICE}/schedules", {"items": []}),
    (lambda a: a.get_feed(), "/api/v1/feed", {"items": []}),
    (lambda a: a.get_firmware(DEVICE), f"/api/v1/devices/{DEVICE}/firmware", {"isUpdateAvailable": False}),
    (lambda a: a.get_installation(INSTALLATION), f"/api/v1/installations/{INSTALLATION}", {"state": "complete"}),
    (lambda a: a.get_installation_options(INSTALLATION), f"/api/v1/installations/{INSTALLATION}/options", [{"key": "ctClamp"}]),
    (lambda a: a.get_v2h_active_schedule(DEVICE), f"/api/trials/v2h/devices/{DEVICE}/schedules/active", {"name": "Default"}),
    (lambda a: a.get_v2h_schedule_presets(), "/api/trials/v2h/schedules/presets", [{"name": "Default"}]),
    (lambda a: a.get_mina_integration(), "/api/v1/integration/mina", {"active": False}),
    (lambda a: a.get_mina_device(), "/api/v1/integration/mina/device", {"confirmed": False}),
    (lambda a: a.get_paua_integration(), "/api/v1/integration/paua", {"active": False}),
    (lambda a: a.get_paua_device(), "/api/v1/integration/paua/device", {"confirmed": False}),
    (lambda a: a.get_rightcharge_device(), "/api/v1/integration/rightcharge/device", {"confirmed": False}),
    (lambda a: a.get_tmc_integration(), "/api/v1/integration/tmc", {"active": False}),
    (lambda a: a.get_tmc_device(), "/api/v1/integration/tmc/device", {"confirmed": False}),
]


@pytest.mark.parametrize(("call", "path", "body"), READS)
def test_read_endpoints_return_the_parsed_body(stub, call, path, body):
    stub.routes[("GET", path)] = (200, body)

    assert call(_api()) == body
    assert stub.calls == [("GET", path, f"Bearer {TOKEN}")]


# The name each read gives itself in error messages, in READS order. Error
# text names the endpoint rather than the URL, which can carry the email.
READ_NAMES = [
    "accounts", "permissions", "connection_method", "mobiles", "notification_settings",
    "available_notification_settings", "notification_schedule", "vehicles",
    "account_integrations", "account_integration", "rewards", "reward_activity", "apps",
    "device_schedules", "feed", "firmware", "installation", "installation_options",
    "v2h_active_schedule", "v2h_presets", "mina", "mina_device", "paua", "paua_device",
    "rightcharge_device", "tmc", "tmc_device",
]


@pytest.mark.parametrize(
    ("call", "path", "name"),
    [(call, path, name) for (call, path, _), name in zip(READS, READ_NAMES, strict=True)],
)
def test_a_failed_read_names_its_endpoint(stub, call, path, name):
    stub.routes[("GET", path)] = (500, {})

    with pytest.raises(IndraApiError) as err:
        call(_api())
    assert str(err.value) == f"GET {name} returned HTTP 500"


LIST_READS = [
    (call, path, body) for call, path, body in READS if isinstance(body, list)
]


@pytest.mark.parametrize(("call", "path", "body"), LIST_READS)
def test_list_endpoints_return_an_empty_list_when_there_is_nothing(stub, call, path, body):
    stub.routes[("GET", path)] = (204, "")

    assert call(_api()) == []


def test_object_endpoints_return_none_when_there_is_no_record(stub):
    stub.routes[("GET", f"/api/v1/devices/{DEVICE}/firmware")] = (404, "")

    assert _api().get_firmware(DEVICE) is None


@pytest.mark.parametrize(
    "call",
    [
        lambda a: a.get_connection_method("../accounts"),
        lambda a: a.get_account_integrations("1/rewards"),
        lambda a: a.get_account_integration(ACCOUNT, "x?y=1"),
        lambda a: a.get_rewards("not-a-uuid"),
        lambda a: a.get_reward_activity(""),
        lambda a: a.get_device_schedules("abc"),
        lambda a: a.get_firmware("abc"),
        lambda a: a.get_installation("abc"),
        lambda a: a.get_installation_options("abc"),
        lambda a: a.get_v2h_active_schedule("abc"),
    ],
)
def test_ids_that_are_not_uuids_are_refused_before_any_request(stub, call):
    with pytest.raises(ValueError):
        call(_api())
    assert stub.calls == []


def test_expired_login_raises_auth_error(stub):
    stub.routes[("GET", "/api/vehicles")] = (401, {})

    with pytest.raises(IndraAuthError):
        _api().get_vehicles()


def test_server_fault_raises_api_error_rather_than_an_empty_list(stub):
    stub.routes[("GET", "/api/accounts")] = (500, {})

    with pytest.raises(IndraApiError):
        _api().get_accounts()


def test_telemetry_range_puts_both_times_in_the_path_as_utc_with_z(stub):
    london_summer = timezone(timedelta(hours=1))
    start = datetime(2026, 7, 1, 1, 0, 0, 123456, tzinfo=london_summer)
    end = datetime(2026, 7, 1, 12, 30, tzinfo=UTC)
    path = f"/api/telemetry/devices/{DEVICE}/2026-07-01T00:00:00Z/2026-07-01T12:30:00Z"
    samples = [{"time": "2026-07-01T00:00:00Z", "data": {"powerToEv": 0}}]
    stub.routes[("GET", path)] = (200, samples)

    assert _api().get_device_telemetry_range(DEVICE, start, end) == samples


def test_telemetry_range_with_no_samples_is_an_empty_list(stub):
    start = datetime(2026, 7, 1, tzinfo=UTC)
    path = f"/api/telemetry/devices/{DEVICE}/2026-07-01T00:00:00Z/2026-07-01T00:00:00Z"
    stub.routes[("GET", path)] = (204, "")

    assert _api().get_device_telemetry_range(DEVICE, start, start) == []


class _ZoneWithoutOffset(tzinfo):
    """A zone that is set but cannot say its offset, which is as good as naive."""

    def utcoffset(self, moment):
        return None


NAIVE = "telemetry times must be timezone-aware"


@pytest.mark.parametrize(
    ("start", "end", "message"),
    [
        (datetime(2026, 7, 1), datetime(2026, 7, 2, tzinfo=UTC), NAIVE),
        (datetime(2026, 7, 1, tzinfo=UTC), datetime(2026, 7, 2), NAIVE),
        (datetime(2026, 7, 1, tzinfo=_ZoneWithoutOffset()), datetime(2026, 7, 2, tzinfo=UTC), NAIVE),
        (datetime(2026, 7, 2, tzinfo=UTC), datetime(2026, 7, 1, tzinfo=UTC), "start must not be after end"),
    ],
    ids=["naive start", "naive end", "zone without offset", "start after end"],
)
def test_telemetry_range_refuses_naive_or_reversed_times(stub, start, end, message):
    with pytest.raises(ValueError) as err:
        _api().get_device_telemetry_range(DEVICE, start, end)
    assert (str(err.value), stub.calls) == (message, [])


def test_telemetry_range_refuses_a_device_id_that_is_not_a_uuid(stub):
    moment = datetime(2026, 7, 1, tzinfo=UTC)

    with pytest.raises(ValueError):
        _api().get_device_telemetry_range("../x", moment, moment)
