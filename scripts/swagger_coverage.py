"""Report which Indra swagger operations the integration's API client calls.

Usage (from the repository root):

    python scripts/swagger_coverage.py          # rewrite docs/coverage.md
    python scripts/swagger_coverage.py --check  # exit 1 if it is out of date
    python scripts/swagger_coverage.py --refresh  # re-read Indra's live swagger first

The client side is read from ``custom_components/indra/api.py`` with ``ast``:
inside each method, every ``f"{API_URL}/path..."`` literal is paired with the
HTTP verb string used in the same method, and the first argument of every
``self._get_json(path, ...)`` call is a GET of that path. No network access is needed: the swagger
side is ``docs/swagger-operations.json``, which keeps only each operation's method
and path and the schema property names, not Indra's document itself. ``--refresh``
downloads the live swagger from SWAGGER_URL and rewrites that file.
"""

from __future__ import annotations

import ast
import json
import re
import sys
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OPERATIONS_PATH = ROOT / "docs" / "swagger-operations.json"
SWAGGER_URL = "https://api.indra.co.uk/swagger/v1/swagger.json"
DOWNLOAD_TIMEOUT = 60
API_PATH = ROOT / "custom_components" / "indra" / "api.py"
REPORT_PATH = ROOT / "docs" / "coverage.md"

HTTP_VERBS = ("GET", "POST", "PUT", "DELETE", "PATCH")
PARAMETER = "{}"
SUMMARY_MAX_LENGTH = 90

# Operations the integration deliberately never calls, keyed by
# (verb, swagger path). Each reason is shown in place of "no" in the report,
# so a gap someone chose is not mistaken for one nobody has got to yet.
_SIGN_UP = "account sign-up; personal data in the URL"
_MIGRATION = "legacy account migration; personal data in the URL"
_MARKETING = "marketing preferences, not charger data"
_POSTCODE = "postcode lookup, not charger data"
_ONBOARDING = "installer onboarding"
_INSTALLER_SETTING = "installer setting"
_ACCOUNT_WRITE = "account/app management write not offered by this integration"

EXCLUDED: dict[tuple[str, str], str] = {
    ("GET", "/api/user/verify/{email}/{mobileHash}/{hash}"): _SIGN_UP,
    ("POST", "/api/user/add/{email}/{emailHash}"): _SIGN_UP,
    ("GET", "/api/user/exists/{email}/{mac}"): _SIGN_UP,
    ("POST", "/api/user/personaldetails"): "writes personal details",
    ("GET", "/api/user/marketingpreferences"): _MARKETING,
    ("POST", "/api/user/marketingpreferences"): _MARKETING,
    ("GET", "/api/user/allmarketingpreferences"): _MARKETING,
    ("POST", "/api/user/appfeedback"): "app feedback, not charger data",
    ("GET", "/api/migrate/user/{email}"): _MIGRATION,
    ("GET", "/api/migrate/device/{mac}/{postcode}"): _MIGRATION,
    ("POST", "/api/migrate/begin/{mac}"): _MIGRATION,
    ("GET", "/api/migrate/status/{mac}"): _MIGRATION,
    ("GET", "/api/address/find"): _POSTCODE,
    ("GET", "/api/address/retrieve"): _POSTCODE,
    ("POST", "/api/devices/relinquish/{deviceUid}"): "deletes the account",
    ("GET", "/api/devices/mac/{macAddress}"): _ONBOARDING,
    ("POST", "/api/devices/confirm/{macAddress}/{locationUid}"): _ONBOARDING,
    ("GET", "/api/v1/devices/{macAddress}/installation-preflight"): _ONBOARDING,
    ("POST", "/api/v1/installations"): _ONBOARDING,
    ("PUT", "/api/v1/devices/{deviceUid}/firmware/latest"): "firmware flashing",
    ("PUT", "/api/command/turbineoverride/on/{deviceUid}"): _INSTALLER_SETTING,
    ("PUT", "/api/command/turbineoverride/off/{deviceUid}"): _INSTALLER_SETTING,
    ("PUT", "/api/devices/{deviceUid}/solar/available"): _INSTALLER_SETTING,
    ("PUT", "/api/devices/{deviceUid}/solar/unavailable"): _INSTALLER_SETTING,
    ("GET", "/api/vehicles/lookup/{vrm}"): "vehicle registration in the URL",
    ("POST", "/api/mobile"): _ACCOUNT_WRITE,
    ("PUT", "/api/mobile/{mobileUid}"): _ACCOUNT_WRITE,
    ("PUT", "/api/notification/setting"): _ACCOUNT_WRITE,
    ("PUT", "/api/notification/schedule"): _ACCOUNT_WRITE,
    ("POST", "/api/schedules"): _ACCOUNT_WRITE,
    ("PUT", "/api/schedules/{id}"): _ACCOUNT_WRITE,
    ("DELETE", "/api/schedules/{id}"): _ACCOUNT_WRITE,
    ("POST", "/api/tariffs"): _ACCOUNT_WRITE,
    ("POST", "/api/vehicles"): _ACCOUNT_WRITE,
    ("PUT", "/api/vehicles/{vehicleUID}"): _ACCOUNT_WRITE,
    ("DELETE", "/api/vehicles/{vehicleUID}"): _ACCOUNT_WRITE,
    ("POST", "/api/v1/accounts/{accountId}/integrations"): _ACCOUNT_WRITE,
    ("DELETE", "/api/v1/accounts/{accountId}/integrations/{integrationId}"): _ACCOUNT_WRITE,
    ("POST", "/api/v1/accounts/{accountId}/integrations/preflight"): _ACCOUNT_WRITE,
    ("POST", "/api/v1/accounts/{accountId}/rewards/claims"): _ACCOUNT_WRITE,
    ("POST", "/api/trials/v2h/schedules"): _ACCOUNT_WRITE,
    ("PATCH", "/api/v1/installations/{installationUid}"): _ACCOUNT_WRITE,
    ("POST", "/api/v1/integration/mina"): _ACCOUNT_WRITE,
    ("POST", "/api/v1/integration/paua"): _ACCOUNT_WRITE,
    ("POST", "/api/v1/integration/rightcharge"): _ACCOUNT_WRITE,
    ("POST", "/api/v1/integration/tmc"): _ACCOUNT_WRITE,
}


@dataclass(frozen=True)
class Row:
    """One swagger operation and the client method that calls it, if any."""

    method: str
    path: str
    summary: str
    client_method: str | None
    excluded_reason: str | None = None


def _normalise(path: str) -> str:
    """Replace every ``{name}`` with ``{}`` so parameter names don't matter."""
    return re.sub(r"\{[^}]*\}", PARAMETER, path)


GET_JSON_HELPER = "_get_json"


def _literal_path(node: ast.expr) -> str | None:
    """A string or f-string as a path, with each ``{expression}`` as ``{}``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value if isinstance(part, ast.Constant) else PARAMETER
            for part in node.values
        )
    return None


def _url_path(node: ast.JoinedStr) -> str | None:
    """The path of an ``f"{API_URL}/..."`` literal, with holes as ``{}``.

    ``f"{API_URL}{path}"`` (a helper forwarding its argument) is not a path.
    """
    first, *rest = node.values
    is_api_url = (
        isinstance(first, ast.FormattedValue)
        and isinstance(first.value, ast.Name)
        and first.value.id == "API_URL"
    )
    if not is_api_url:
        return None
    path = _literal_path(ast.JoinedStr(values=rest))
    return path if path.startswith("/") else None


def _get_json_paths(nodes: list[ast.AST]) -> list[str]:
    """Paths passed as the first argument to ``self._get_json``."""
    paths = []
    for node in nodes:
        is_helper_call = (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == GET_JSON_HELPER
            and node.args
        )
        if is_helper_call and (path := _literal_path(node.args[0])):
            paths.append(path)
    return paths


def implemented_endpoints(api_source: str) -> dict[tuple[str, str], str]:
    """Map (verb, normalised path) to the client method that calls it."""
    found: dict[tuple[str, str], str] = {}
    for function in ast.walk(ast.parse(api_source)):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(ast.walk(function))
        paths = [p for n in nodes if isinstance(n, ast.JoinedStr) and (p := _url_path(n))]
        verbs = [
            n.value for n in nodes if isinstance(n, ast.Constant) and n.value in HTTP_VERBS
        ]
        for verb, path in zip(verbs, paths):
            found[(verb, path)] = function.name
        for path in _get_json_paths(nodes):
            found[("GET", path)] = function.name
    return found


def _segments_match(client_path: str, swagger_path: str) -> int | None:
    """Count literal segments shared by the two paths, or None if they differ."""
    client, swagger = client_path.split("/"), _normalise(swagger_path).split("/")
    if len(client) != len(swagger):
        return None
    literal_matches = 0
    for client_segment, swagger_segment in zip(client, swagger):
        if client_segment == swagger_segment and client_segment != PARAMETER:
            literal_matches += 1
        elif swagger_segment != PARAMETER:
            return None
    return literal_matches


def _best_swagger_match(
    swagger: dict, verb: str, client_path: str
) -> str | None:
    """The swagger path a client call targets, preferring literal matches.

    ``/transactions/latest`` fits both ``/transactions/latest`` and
    ``/transactions/{id}``; the one with more literal segments wins.
    """
    best, best_score = None, -1
    for swagger_path, operations in swagger["paths"].items():
        if verb.lower() not in operations:
            continue
        score = _segments_match(client_path, swagger_path)
        if score is not None and score > best_score:
            best, best_score = swagger_path, score
    return best


def _claimed_operations(
    swagger: dict, implemented: dict[tuple[str, str], str]
) -> dict[tuple[str, str], str]:
    """Map (verb, swagger path) to the client method that calls it."""
    claimed: dict[tuple[str, str], str] = {}
    for (verb, client_path), client_method in implemented.items():
        target = _best_swagger_match(swagger, verb, client_path)
        if target is not None:
            claimed[(verb, target)] = client_method
    return claimed


def _summary(operation: dict) -> str:
    """The operation's summary on one line, shortened, safe in a table cell."""
    summary = " ".join((operation.get("summary") or "").split())
    if len(summary) > SUMMARY_MAX_LENGTH:
        summary = summary[: SUMMARY_MAX_LENGTH - 1].rstrip() + "…"
    return summary.replace("|", "/")


def build_rows(
    swagger: dict,
    implemented: dict[tuple[str, str], str],
    excluded: Mapping[tuple[str, str], str] | None = None,
) -> list[Row]:
    """One row per swagger operation, in swagger order."""
    claimed = _claimed_operations(swagger, implemented)
    excluded = excluded or {}
    rows = []
    for path, operations in swagger["paths"].items():
        for verb in HTTP_VERBS:
            operation = operations.get(verb.lower())
            if operation is not None:
                key = (verb, path)
                rows.append(
                    Row(verb, path, _summary(operation), claimed.get(key), excluded.get(key))
                )
    return rows


def invalid_exclusions(
    swagger: dict,
    implemented: dict[tuple[str, str], str],
    excluded: Mapping[tuple[str, str], str],
) -> list[tuple[str, str]]:
    """Exclusions naming no swagger operation, or one the client does call."""
    claimed = _claimed_operations(swagger, implemented)
    return [
        (verb, path)
        for verb, path in excluded
        if verb.lower() not in swagger["paths"].get(path, {}) or (verb, path) in claimed
    ]


def unknown_client_endpoints(
    swagger: dict, implemented: dict[tuple[str, str], str]
) -> list[tuple[str, str, str]]:
    """Client calls that match no swagger operation (typos, retired routes)."""
    return [
        (verb, path, method)
        for (verb, path), method in implemented.items()
        if _best_swagger_match(swagger, verb, path) is None
    ]


def _status(row: Row) -> str:
    """The Implemented cell: the client method, the exclusion reason, or "no"."""
    if row.client_method:
        return f"yes (`{row.client_method}`)"
    if row.excluded_reason:
        return f"excluded: {row.excluded_reason}"
    return "no"


def _excluded_phrase(count: int) -> str:
    """'1 is excluded on purpose' / '3 are excluded on purpose'."""
    verb = "is" if count == 1 else "are"
    return f"{count} {verb} excluded on purpose"


def render_markdown(rows: list[Row], unknown: list[tuple[str, str, str]]) -> str:
    """The coverage report as markdown."""
    done = sum(row.client_method is not None for row in rows)
    skipped = sum(row.excluded_reason is not None for row in rows)
    lines = [
        "# Swagger coverage",
        "",
        "Generated by `python scripts/swagger_coverage.py` from `docs/swagger-operations.json` and",
        "`custom_components/indra/api.py`. Do not edit by hand; a test fails when it is stale.",
        "",
        f"**{done} of {len(rows)} swagger operations have a client method; "
        f"{_excluded_phrase(skipped)}.**",
        "",
        "| Method | Path | Summary | Implemented |",
        "|---|---|---|---|",
    ]
    for row in rows:
        lines.append(f"| {row.method} | `{row.path}` | {row.summary} | {_status(row)} |")
    if unknown:
        lines += ["", "## Client calls with no swagger operation", ""]
        lines += [f"- {verb} `{path}` in `{method}`" for verb, path, method in unknown]
    return "\n".join(lines) + "\n"


def operations_only(swagger: dict) -> dict:
    """Keep each operation's method and path, and the schema property names.

    Summaries, descriptions, schemas and examples are Indra's text and are left
    out, so the repository holds facts about the API rather than a copy of
    Indra's document.
    """
    paths = {
        path: {verb: {} for verb in operations if verb.upper() in HTTP_VERBS}
        for path, operations in swagger["paths"].items()
    }
    names: set[str] = set()
    pending: list[object] = [swagger]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                names.update(properties)
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return {
        "x-source": SWAGGER_URL,
        "paths": {path: verbs for path, verbs in paths.items() if verbs},
        "properties": {name: {} for name in sorted(names)},
    }


def _download_swagger() -> dict:
    with urllib.request.urlopen(SWAGGER_URL, timeout=DOWNLOAD_TIMEOUT) as response:
        return json.load(response)


def refresh_operations(
    fetch: Callable[[], dict] = _download_swagger, path: Path | None = None
) -> None:
    """Rewrite the operation list from Indra's live swagger."""
    target = path or OPERATIONS_PATH
    target.write_text(json.dumps(operations_only(fetch()), indent=1) + "\n")


def generate() -> str:
    """The report for the committed swagger and client."""
    swagger = json.loads(OPERATIONS_PATH.read_text())
    implemented = implemented_endpoints(API_PATH.read_text())
    return render_markdown(
        build_rows(swagger, implemented, EXCLUDED),
        unknown_client_endpoints(swagger, implemented),
    )


def main(argv: list[str]) -> int:
    if "--refresh" in argv:
        refresh_operations()
    report = generate()
    if "--check" in argv:
        return 0 if REPORT_PATH.read_text() == report else 1
    REPORT_PATH.write_text(report)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
