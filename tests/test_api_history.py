"""Tests for the read-only history, report, tariff and transaction endpoints.

Real HTTP against the local stub server in conftest.py; no live API.
"""

from datetime import date

import aiohttp
import pytest

from custom_components.indra.api import IndraApi, IndraApiError, IndraAuthError

TOKEN = "t" * 64
DEVICE = "3f1c2a9e-0000-4000-8000-00000000d001"
VEHICLE = "3f1c2a9e-0000-4000-8000-00000000e001"
SESSION = "3f1c2a9e-0000-4000-8000-00000000a001"
TARIFF = "3f1c2a9e-0000-4000-8000-00000000f001"
SUPPLIER = "3f1c2a9e-0000-4000-8000-00000000b001"
LOCATION = "3f1c2a9e-0000-4000-8000-00000000c001"

# Shape copied from a real session (ids replaced).
SESSION_RECORD = {
    "id": SESSION,
    "deviceUId": DEVICE,
    "start": "2024-09-11T19:26:49.367Z",
    "end": "2024-09-12T07:44:27.72Z",
    "chargeOwner": {"id": 1, "name": "Indra"},
    "totals": {"costInclTax": 0, "energyExportedKwh": 0, "energyImportedKwh": 59.4, "energyKwh": 59.4, "rangeMiles": 171.7},
    "subTotals": [{"name": "Standard", "costInclTax": 0, "energyExportedKwh": 0, "energyImportedKwh": 59.4, "energyKwh": 59.4, "rangeMiles": 171.7}],
    "events": [{"start": "2024-09-11T23:30:00Z", "end": "2024-09-12T03:30:00Z", "title": "TODO: Event title", "description": "TODO: Event description"}],
}


def _api(session: aiohttp.ClientSession) -> IndraApi:
    return IndraApi(session, "user@example.com", mobile_key="mk", jwt_token=TOKEN)


@pytest.mark.parametrize(
    ("call", "path", "body"),
    [
        (lambda a: a.get_transaction_index(2026, 2), "/api/reports/transactions/index/2026/2", [{"id": SESSION, "localStartDate": "2026-02-01T00:00:00"}]),
        (lambda a: a.get_transaction_index(2026, 2, vehicle_uid=VEHICLE), f"/api/reports/transactions/index/2026/2?vehicleUId={VEHICLE}", []),
        (lambda a: a.get_transaction(SESSION), f"/api/reports/transactions/{SESSION}", SESSION_RECORD),
        (lambda a: a.get_transaction_telemetry(SESSION), f"/api/reports/transactions/{SESSION}/telemetry", [{"time": "2026-02-03T01:00:00Z", "powerKw": 7.1, "tariffRateType": 1}]),
        (lambda a: a.get_daily_report(date(2026, 2, 3)), "/api/reports/daily/2026/2/3", {"date": "2026-02-03", "totals": {"energyKwh": 7.2}}),
        (lambda a: a.get_weekly_report(2026, 6), "/api/reports/weekly/2026/6", {"yearWeek": "2026-06"}),
        (lambda a: a.get_monthly_report(2026, 2), "/api/reports/monthly/2026/2", {"yearMonth": "2026-02"}),
        (lambda a: a.get_device_tariff(DEVICE), f"/api/devices/{DEVICE}/tariff", {"name": "Intelligent Octopus Go", "tariffUid": TARIFF}),
        (lambda a: a.get_suppliers(), "/api/suppliers", [{"supplierUId": SUPPLIER, "name": "Octopus"}]),
        (lambda a: a.get_supplier_tariffs(SUPPLIER), f"/api/suppliers/{SUPPLIER}/tariffs", [{"tariffUid": TARIFF, "tariffName": "Go"}]),
        (lambda a: a.get_supplier_tariffs(SUPPLIER, location_uid=LOCATION), f"/api/suppliers/{SUPPLIER}/tariffs?locationUId={LOCATION}", []),
        (lambda a: a.get_tariff(TARIFF), f"/api/tariffs/{TARIFF}", {"name": "Go", "tariffRates": []}),
        (lambda a: a.get_active_transaction(DEVICE, VEHICLE), f"/api/transactions/{DEVICE}/{VEHICLE}/active", {"id": SESSION, "isPaused": False}),
        (lambda a: a.get_active_transactions(), "/api/v1/transactions/active", [{"id": SESSION, "deviceUid": DEVICE}]),
        (lambda a: a.get_rightcharge_integration(), "/api/v1/integration/rightcharge", {"active": False}),
    ],
)
async def test_read_endpoints_return_the_parsed_body(
    stub, call, path, body, http_session
):
    stub.routes[("GET", path)] = (200, body)

    assert await call(_api(http_session)) == body
    assert stub.calls == [("GET", path, f"Bearer {TOKEN}")]


@pytest.mark.parametrize("status", [204, 404])
async def test_missing_records_return_none(stub, status, http_session):
    stub.routes[("GET", f"/api/reports/transactions/{SESSION}")] = (status, "")
    stub.routes[("GET", f"/api/devices/{DEVICE}/tariff")] = (status, "")
    stub.routes[("GET", f"/api/transactions/{DEVICE}/{VEHICLE}/active")] = (status, "")

    api = _api(http_session)
    assert (await api.get_transaction(SESSION), await api.get_device_tariff(DEVICE), await api.get_active_transaction(DEVICE, VEHICLE)) == (None, None, None)


async def test_expired_login_raises_auth_error(stub, http_session):
    stub.routes[("GET", "/api/reports/monthly/2026/2")] = (401, {})

    with pytest.raises(IndraAuthError):
        await _api(http_session).get_monthly_report(2026, 2)


@pytest.mark.parametrize("status", [400, 500, 503])
async def test_server_errors_raise_rather_than_look_like_no_history(
    stub, status, http_session
):
    stub.routes[("GET", "/api/reports/transactions/index/2026/2")] = (status, {})

    with pytest.raises(IndraApiError) as err:
        await _api(http_session).get_transaction_index(2026, 2)
    assert not isinstance(err.value, IndraAuthError)


async def test_a_body_that_is_not_json_is_an_api_error(stub, http_session):
    stub.routes[("GET", "/api/reports/monthly/2026/2")] = (200, "<html>maintenance</html>")

    with pytest.raises(IndraApiError):
        await _api(http_session).get_monthly_report(2026, 2)


@pytest.mark.parametrize(
    "call",
    [
        lambda a: a.get_transaction("../devices"),
        lambda a: a.get_transaction_telemetry("not-a-uuid"),
        lambda a: a.get_device_tariff("x/../../lock"),
        lambda a: a.get_tariff(""),
        lambda a: a.get_supplier_tariffs(SUPPLIER, location_uid="a&b=c"),
        lambda a: a.get_active_transaction(DEVICE, "?"),
        lambda a: a.get_transaction_index(2026, 13),
        lambda a: a.get_transaction_index(2026, 2, vehicle_uid="x"),
        lambda a: a.get_monthly_report(2026, 0),
        lambda a: a.get_weekly_report(2026, 54),
    ],
)
async def test_invalid_ids_and_dates_are_rejected_before_any_request(
    stub, call, http_session
):
    with pytest.raises(ValueError):
        await call(_api(http_session))
    assert stub.calls == []
