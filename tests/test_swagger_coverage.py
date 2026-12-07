"""Tests for the swagger coverage report (scripts/swagger_coverage.py)."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import swagger_coverage as cov  # noqa: E402

API_SOURCE = '''
class Api:
    def get_devices(self):
        return self._request("GET", f"{API_URL}/api/devices", "devices")

    async def start_boost(self, device_uid):
        return await self._command("POST", f"{API_URL}/api/command/boost/start/{device_uid}", "b", (200,))

    def request_magic_link(self):
        url = f"{API_URL}/api/user/check/{self.email}/{self.mobile_key}/1"
        return self._request("GET", url, "magic_link")

    def lock(self, uid):
        return self._command("PUT", f"{API_URL}/lock/{uid}", "lock", (200,))

    def _get_json(self, path, name):
        return self._request("GET", f"{API_URL}{path}", name)

    def get_report(self, year):
        """/api/reports/daily is not a call: docstrings are ignored."""
        return self._get_json(f"/api/reports/monthly/{year}/{_m(1)}", "monthly")

    async def get_suppliers(self):
        return await self._get_json("/api/suppliers", "suppliers")
'''

SWAGGER = {
    "paths": {
        "/api/devices": {"get": {"summary": "List"}},
        "/api/command/boost/start/{deviceUid}": {"post": {}},
        "/api/user/check/{email}/{mobileKey}/{os}": {"get": {}},
        "/lock/{deviceUid}": {"put": {}},
        "/api/reports/daily/{year}/{month}/{day}": {"get": {"summary": "Daily"}},
        "/api/schedules/{id}": {"delete": {}, "put": {}},
        "/api/reports/monthly/{year}/{month}": {"get": {}},
        "/api/suppliers": {"get": {}},
    }
}


def test_implemented_endpoints_pairs_each_method_with_its_url():
    assert cov.implemented_endpoints(API_SOURCE) == {
        ("GET", "/api/devices"): "get_devices",
        ("POST", "/api/command/boost/start/{}"): "start_boost",
        ("GET", "/api/user/check/{}/{}/1"): "request_magic_link",
        ("PUT", "/lock/{}"): "lock",
        ("GET", "/api/reports/monthly/{}/{}"): "get_report",
        ("GET", "/api/suppliers"): "get_suppliers",
    }


def test_rows_match_swagger_paths_ignoring_parameter_names_and_literal_segments():
    rows = {(r.method, r.path): r for r in cov.build_rows(SWAGGER, cov.implemented_endpoints(API_SOURCE))}

    assert rows[("GET", "/api/user/check/{email}/{mobileKey}/{os}")].client_method == "request_magic_link"
    assert rows[("PUT", "/lock/{deviceUid}")].client_method == "lock"
    assert rows[("GET", "/api/reports/daily/{year}/{month}/{day}")].client_method is None
    assert rows[("DELETE", "/api/schedules/{id}")].client_method is None


def test_client_calls_to_paths_not_in_swagger_are_reported():
    source = API_SOURCE + '''
    def odd(self):
        return self._request("GET", f"{API_URL}/api/not/in/swagger", "x")
'''
    unknown = cov.unknown_client_endpoints(SWAGGER, cov.implemented_endpoints(source))
    assert unknown == [("GET", "/api/not/in/swagger", "odd")]


def test_markdown_lists_counts_and_every_gap():
    rows = cov.build_rows(SWAGGER, cov.implemented_endpoints(API_SOURCE))
    text = cov.render_markdown(rows, [])

    assert "6 of 9" in text
    assert "| GET | `/api/reports/daily/{year}/{month}/{day}` | Daily | no |" in text
    assert "| GET | `/api/devices` | List | yes (`get_devices`) |" in text


def test_committed_coverage_doc_is_current():
    """docs/coverage.md must be regenerated whenever api.py or the swagger changes."""
    assert (ROOT / "docs" / "coverage.md").read_text() == cov.generate()


EXCLUDED = {("DELETE", "/api/schedules/{id}"): "account write"}


def test_excluded_operations_show_their_reason_instead_of_no():
    rows = cov.build_rows(SWAGGER, cov.implemented_endpoints(API_SOURCE), EXCLUDED)
    text = cov.render_markdown(rows, [])

    assert "| DELETE | `/api/schedules/{id}` |  | excluded: account write |" in text
    assert "| PUT | `/api/schedules/{id}` |  | no |" in text


def test_summary_counts_excluded_operations_separately():
    rows = cov.build_rows(SWAGGER, cov.implemented_endpoints(API_SOURCE), EXCLUDED)

    assert "**6 of 9 swagger operations have a client method; 1 is excluded on purpose.**" in cov.render_markdown(rows, [])


def test_an_exclusion_naming_no_swagger_operation_is_reported():
    stale = {**EXCLUDED, ("GET", "/api/gone"): "retired"}

    assert cov.invalid_exclusions(SWAGGER, cov.implemented_endpoints(API_SOURCE), stale) == [("GET", "/api/gone")]


def test_an_exclusion_of_an_implemented_operation_is_reported():
    clash = {("GET", "/api/devices"): "not wanted"}

    assert cov.invalid_exclusions(SWAGGER, cov.implemented_endpoints(API_SOURCE), clash) == [("GET", "/api/devices")]


def test_every_committed_exclusion_names_an_unimplemented_swagger_operation():
    swagger = json.loads((ROOT / "docs" / "swagger-operations.json").read_text())
    source = (ROOT / "custom_components" / "indra" / "api.py").read_text()

    assert cov.invalid_exclusions(swagger, cov.implemented_endpoints(source), cov.EXCLUDED) == []



def test_every_remaining_gap_is_either_a_transaction_command_or_the_password_login():
    """Anything not implemented and not excluded is work another change owns."""
    swagger = json.loads((ROOT / "docs" / "swagger-operations.json").read_text())
    source = (ROOT / "custom_components" / "indra" / "api.py").read_text()
    rows = cov.build_rows(swagger, cov.implemented_endpoints(source), cov.EXCLUDED)

    gaps = {row.path for row in rows if not row.client_method and not row.excluded_reason}

    assert gaps == {"/api/authorize/token"} | {
        p for p in gaps if p.startswith("/api/transactions/{transactionUid}/")
    }


def test_every_client_call_exists_in_the_swagger():
    swagger = json.loads((ROOT / "docs" / "swagger-operations.json").read_text())
    source = (ROOT / "custom_components" / "indra" / "api.py").read_text()

    assert cov.unknown_client_endpoints(swagger, cov.implemented_endpoints(source)) == []


def test_the_operation_list_keeps_methods_paths_and_property_names_only():
    swagger = {
        "info": {"title": "IndraAPI"},
        "paths": {
            "/api/devices": {
                "get": {"summary": "Indra's words", "responses": {"200": {}}},
                "parameters": [],
            },
        },
        "components": {"schemas": {"Device": {"properties": {"deviceUID": {}, "mac": {}}}}},
    }

    assert cov.operations_only(swagger) == {
        "x-source": cov.SWAGGER_URL,
        "paths": {"/api/devices": {"get": {}}},
        "properties": {"deviceUID": {}, "mac": {}},
    }


def test_refresh_rewrites_the_operation_list_from_the_downloaded_swagger(tmp_path):
    target = tmp_path / "operations.json"

    cov.refresh_operations(fetch=lambda: {"paths": {"/api/x": {"put": {"summary": "s"}}}}, path=target)

    assert json.loads(target.read_text())["paths"] == {"/api/x": {"put": {}}}


def test_no_copy_of_indras_swagger_is_committed():
    operations = json.loads((ROOT / "docs" / "swagger-operations.json").read_text())

    assert not (ROOT / "docs" / "swagger.json").exists()
    assert set(operations) == {"x-source", "paths", "properties"}
    assert all(op == {} for verbs in operations["paths"].values() for op in verbs.values())
