"""Tests for the charging-session commands in the API client.

Real HTTP over 127.0.0.1: a local server stands in for api.indra.co.uk and
records the path and JSON body of every request, so these tests show
exactly what would be sent to a real charger.
"""

import json
import threading

import aiohttp
import pytest
from http.server import ThreadingHTTPServer

from custom_components.indra import api as api_module
from custom_components.indra.api import IndraApi, IndraAuthError

from .conftest import RecordingSession, _StubHandler, request_timeout

TOKEN = "t" * 64
SESSION_UID = "0a1b2c3d-0000-4000-8000-00000000c0de"
SESSION_PREFIX = f"/api/transactions/{SESSION_UID}"
BAD_UIDS = ("not-a-uuid", "../devices", f"{SESSION_UID}/../x", "")
MODES_WITHOUT_LIMIT = ("idle", "exportmatch", "loadmatch", "clear")
MODES_WITH_LIMIT = ("charge", "discharge")


class _BodyRecordingHandler(_StubHandler):
    """The shared stub handler, also keeping each request's JSON body."""

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        self.server.bodies.append(json.loads(raw) if raw else None)
        super()._handle()

    do_GET = do_POST = do_PUT = _handle


@pytest.fixture
def server(socket_enabled, monkeypatch):
    """A local stand-in for the Indra API that records request bodies."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _BodyRecordingHandler)
    httpd.routes, httpd.calls, httpd.bodies = {}, [], []
    thread = threading.Thread(target=httpd.serve_forever, name="indra-commands-stub")
    thread.start()
    monkeypatch.setattr(api_module, "API_URL", f"http://127.0.0.1:{httpd.server_port}")
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def _api(session: aiohttp.ClientSession) -> IndraApi:
    return IndraApi(session, "user@example.com", mobile_key="mk", jwt_token=TOKEN)


def _sent(server) -> list[tuple[str, str, object]]:
    """Each request as (method, path, body)."""
    return [(m, p, b) for (m, p, _), b in zip(server.calls, server.bodies)]


# -- pause and resume ---------------------------------------------------------


@pytest.mark.parametrize("action", ["pause", "resume"])
@pytest.mark.parametrize("status", [200, 202])
async def test_pause_and_resume_post_with_no_body_and_succeed_on_200_or_202(
    server, action, status, http_session
):
    server.routes[("POST", f"{SESSION_PREFIX}/{action}")] = (status, {})

    result = await getattr(_api(http_session), f"{action}_transaction")(SESSION_UID)

    assert result is True
    assert _sent(server) == [("POST", f"{SESSION_PREFIX}/{action}", None)]


@pytest.mark.parametrize("action", ["pause", "resume"])
@pytest.mark.parametrize("status", [403, 404, 500])
async def test_pause_and_resume_report_a_refusal_as_false(
    server, action, status, http_session
):
    server.routes[("POST", f"{SESSION_PREFIX}/{action}")] = (status, {})

    assert await getattr(_api(http_session), f"{action}_transaction")(SESSION_UID) is False


@pytest.mark.parametrize("action", ["pause", "resume"])
async def test_pause_and_resume_raise_auth_error_on_401(server, action, http_session):
    server.routes[("POST", f"{SESSION_PREFIX}/{action}")] = (401, {})

    with pytest.raises(IndraAuthError):
        await getattr(_api(http_session), f"{action}_transaction")(SESSION_UID)


@pytest.mark.parametrize("action", ["pause", "resume"])
@pytest.mark.parametrize("uid", BAD_UIDS)
async def test_pause_and_resume_refuse_a_non_uuid_without_sending_anything(
    server, action, uid, http_session
):
    with pytest.raises(ValueError):
        await getattr(_api(http_session), f"{action}_transaction")(uid)

    assert server.calls == []


async def test_uppercase_session_uid_is_sent_in_canonical_form(server, http_session):
    server.routes[("POST", f"{SESSION_PREFIX}/pause")] = (200, {})

    assert await _api(http_session).pause_transaction(SESSION_UID.upper()) is True
    assert server.calls[0][1] == f"{SESSION_PREFIX}/pause"


# -- interrupt ------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES_WITHOUT_LIMIT)
async def test_interrupt_modes_without_a_limit_post_no_body(server, mode, http_session):
    path = f"{SESSION_PREFIX}/interrupt/{mode}"
    server.routes[("POST", path)] = (202, {})

    assert await _api(http_session).interrupt_transaction(SESSION_UID, mode) is True
    assert _sent(server) == [("POST", path, None)]


@pytest.mark.parametrize("mode", MODES_WITH_LIMIT)
async def test_charge_and_discharge_send_the_limit_as_limit_amps(
    server, mode, http_session
):
    path = f"{SESSION_PREFIX}/interrupt/{mode}"
    server.routes[("POST", path)] = (200, {})

    assert await _api(http_session).interrupt_transaction(SESSION_UID, mode, limit=16) is True
    assert _sent(server) == [("POST", path, {"limitAmps": 16.0})]


async def test_a_limit_under_one_amp_is_still_a_positive_limit(server, http_session):
    path = f"{SESSION_PREFIX}/interrupt/charge"
    server.routes[("POST", path)] = (200, {})

    assert await _api(http_session).interrupt_transaction(SESSION_UID, "charge", limit=0.5) is True
    assert _sent(server) == [("POST", path, {"limitAmps": 0.5})]


async def test_interrupt_sends_a_json_content_type(server, http_session):
    seen = {}

    class Spy(_BodyRecordingHandler):
        def _handle(self):
            seen["content_type"] = self.headers.get("Content-Type")
            super()._handle()

        do_POST = _handle

    server.RequestHandlerClass = Spy
    await _api(http_session).interrupt_transaction(SESSION_UID, "charge", limit=8.5)

    assert seen["content_type"] == "application/json"
    assert server.bodies == [{"limitAmps": 8.5}]


async def test_interrupt_refusal_is_false_and_401_is_auth_error(server, http_session):
    path = f"{SESSION_PREFIX}/interrupt/idle"
    server.routes[("POST", path)] = (404, {})
    assert await _api(http_session).interrupt_transaction(SESSION_UID, "idle") is False

    server.routes[("POST", path)] = (401, {})
    with pytest.raises(IndraAuthError):
        await _api(http_session).interrupt_transaction(SESSION_UID, "idle")


@pytest.mark.parametrize(
    ("uid", "mode", "limit"),
    [
        (SESSION_UID, "boost", None),
        (SESSION_UID, "IDLE", None),
        (SESSION_UID, "../pause", None),
        (SESSION_UID, "", None),
        ("not-a-uuid", "idle", None),
        (SESSION_UID, "charge", None),
        (SESSION_UID, "discharge", None),
        (SESSION_UID, "idle", 16),
        (SESSION_UID, "clear", 16),
        (SESSION_UID, "charge", 0),
        (SESSION_UID, "charge", -6),
        (SESSION_UID, "charge", float("nan")),
        (SESSION_UID, "charge", float("inf")),
        (SESSION_UID, "charge", "16"),
        (SESSION_UID, "charge", True),
    ],
)
async def test_interrupt_refuses_bad_input_without_sending_anything(
    server, uid, mode, limit, http_session
):
    with pytest.raises(ValueError):
        await _api(http_session).interrupt_transaction(uid, mode, limit=limit)

    assert server.calls == []


def test_interrupt_modes_are_the_six_in_the_swagger():
    assert set(IndraApi.INTERRUPT_MODES) == {
        "idle", "charge", "discharge", "exportmatch", "loadmatch", "clear",
    }
    assert IndraApi.INTERRUPT_MODES_WITH_LIMIT == frozenset(MODES_WITH_LIMIT)


# -- transport failures --------------------------------------------------------


async def test_unreachable_api_makes_a_session_command_return_false(
    socket_enabled, monkeypatch, caplog, http_session
):
    monkeypatch.setattr(api_module, "API_URL", "http://127.0.0.1:9")

    assert await _api(http_session).pause_transaction(SESSION_UID) is False
    messages = [
        r.getMessage() for r in caplog.records if r.name == api_module.__name__
    ]
    assert messages == ["POST pause_transaction failed: ClientConnectorError"]


async def test_session_commands_pass_the_request_timeout(server, http_session):
    session = RecordingSession(http_session)
    api = _api(session)
    await api.pause_transaction(SESSION_UID)
    await api.resume_transaction(SESSION_UID)
    for mode in MODES_WITHOUT_LIMIT:
        await api.interrupt_transaction(SESSION_UID, mode)
    for mode in MODES_WITH_LIMIT:
        await api.interrupt_transaction(SESSION_UID, mode, limit=10)

    assert session.timeouts == [request_timeout()] * 8
