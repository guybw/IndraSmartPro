"""Shared fixtures for the Indra tests."""

import json
import os
import threading
import time
from collections.abc import AsyncIterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, PropertyMock, patch

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.indra import api as api_module
from custom_components.indra.api import IndraApi
from custom_components.indra.const import CONF_JWT_TOKEN, CONF_MOBILE_KEY, DOMAIN

from . import fixtures

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/indra."""
    yield


@pytest.fixture(autouse=True)
def recorder_counted_as_loaded(request: pytest.FixtureRequest) -> None:
    """Let the integration load without a database in tests that need none.

    manifest.json depends on recorder for indra.import_statistics. Starting a
    real recorder for every test would be slow, so tests that do not ask for
    one (via recorder_mock) mark it as loaded, as Home Assistant's own tests do.
    """
    if "hass" in request.fixturenames and "recorder_mock" not in request.fixturenames:
        request.getfixturevalue("hass").config.components.add("recorder")


@pytest.fixture
def all_entities_enabled():
    """Create every entity enabled, including those disabled by default.

    For tests that read every entity's state, the snapshot among them.
    """
    with patch(
        "homeassistant.helpers.entity.Entity.entity_registry_enabled_default",
        new_callable=PropertyMock,
        return_value=True,
    ):
        yield


# Half an hour off UTC, so converting to the host's zone instead of UTC
# moves an hour boundary. Tests otherwise run with the process in UTC,
# where the two conversions cannot be told apart.
HALF_HOUR_OFFSET_ZONE = "Asia/Kolkata"


@pytest.fixture
def host_in_a_half_hour_zone():
    """Run the test with the Python process's own time zone off UTC by 5:30."""
    previous = os.environ.get("TZ")
    os.environ["TZ"] = HALF_HOUR_OFFSET_ZONE
    time.tzset()
    try:
        yield
    finally:
        if previous is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = previous
        time.tzset()


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A config entry as created by a successful magic-link login."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"Indra Charger ({fixtures.EMAIL})",
        unique_id=fixtures.EMAIL,
        data={
            "email": fixtures.EMAIL,
            CONF_MOBILE_KEY: "00000000-0000-4000-8000-000000000001",
            CONF_JWT_TOKEN: "x" * 64,
        },
    )


@contextmanager
def mock_api(scenario: dict | None = None, **overrides):
    """Patch IndraApi's network methods to return fixture data.

    ``scenario`` is one of the dicts in fixtures.SCENARIOS. Any keyword
    argument replaces that method's mock (pass a side_effect callable or
    an exception instance via ``side_effect=``).
    """
    data = scenario or fixtures.SCENARIOS["idle"]
    methods = {
        "validate_token": {"return_value": True},
        "refresh_token": {"return_value": True},
        "get_devices": {"return_value": data["devices"]},
        "get_device_properties": {"side_effect": lambda uid: data["properties"]},
        "get_telemetry": {"side_effect": lambda uid: {}},
        "get_solar_status": {"side_effect": lambda uid: data["solar"]},
        "get_device_telemetry": {"side_effect": lambda uid: data["device_telemetry"]},
        "get_current_transaction": {"side_effect": lambda uid: data["transaction"]},
        "get_schedules": {"return_value": data["schedules"]},
        "get_transaction_index": {"return_value": []},
        "get_transaction": {"return_value": None},
        "get_daily_report": {"return_value": None},
        "get_monthly_report": {"return_value": None},
        "start_boost": {"return_value": True},
        "stop_boost": {"return_value": True},
        "lock_charger": {"return_value": True},
        "unlock_charger": {"return_value": True},
        "enable_solar": {"return_value": True},
        "disable_solar": {"return_value": True},
    }
    methods.update(overrides)
    started = []
    mocks = {}
    try:
        for name, kwargs in methods.items():
            patcher = patch.object(IndraApi, name, **kwargs)
            mocks[name] = patcher.start()
            started.append(patcher)
        yield mocks
    finally:
        for patcher in reversed(started):
            patcher.stop()


class _StubHandler(BaseHTTPRequestHandler):
    """Answers from the server's `routes` table and records each request."""

    def _handle(self):
        self.server.calls.append(
            (self.command, self.path, self.headers.get("Authorization"))
        )
        status, body = self.server.routes.get(
            (self.command, self.path), (404, {"error": "not found"})
        )
        payload = body if isinstance(body, str) else json.dumps(body)
        data = payload.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = _handle

    def log_message(self, *args):  # keep test output quiet
        pass


@pytest.fixture
def stub(socket_enabled, monkeypatch):
    """A local HTTP server standing in for api.indra.co.uk."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    server.routes = {}
    server.calls = []
    thread = threading.Thread(target=server.serve_forever, name="indra-stub")
    thread.start()
    monkeypatch.setattr(api_module, "API_URL", f"http://127.0.0.1:{server.server_port}")
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
async def http_session() -> AsyncIterator[aiohttp.ClientSession]:
    """A real aiohttp session, for API tests that talk to a local server.

    In Home Assistant the client is handed the shared session; here each
    test gets its own, closed when the test ends.
    """
    async with aiohttp.ClientSession() as session:
        yield session


def offline_session() -> MagicMock:
    """A session for a client whose network calls are mocked or never made."""
    return MagicMock(spec=aiohttp.ClientSession)


def request_timeout() -> aiohttp.ClientTimeout:
    """The timeout the client should pass with every request."""
    return aiohttp.ClientTimeout(total=api_module.REQUEST_TIMEOUT)


class RecordingSession:
    """Wraps a session's ``request`` and records the timeout of every call.

    It offers nothing else, so a client method that used ``get`` or ``post``
    instead of going through ``request`` fails with AttributeError.
    """

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session
        self.timeouts: list[aiohttp.ClientTimeout | None] = []

    def request(self, method: str, url: str, **kwargs):
        self.timeouts.append(kwargs.get("timeout"))
        return self._session.request(method, url, **kwargs)
