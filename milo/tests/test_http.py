"""Milo serves health without calling Apollo or Gaia."""

from __future__ import annotations

import io
import json
import logging
import threading
import unittest
import urllib.error
import urllib.request
from typing import Any

from gaia.auth import MILO_TOKEN_ENV
from gaia.client import URL_ENV

from milo.apollo import ApolloClient, ApolloError
from milo.http import APOLLO_URL_ENV, HOST_ENV, PORT_ENV, App, bind, settings_from_environ

TOKEN = "milo-service-token"
SESSION = "example-session-token"


class _Recording:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        def called(*_args: object, **_kwargs: object) -> None:
            self.calls.append(name)
            raise AssertionError(name)

        return called


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _call(
    app: App,
    method: str,
    path: str,
    body: object = None,
    *,
    authorization: str | None = None,
) -> tuple[int, object]:
    raw = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(raw)),
        "wsgi.input": io.BytesIO(raw),
    }
    if authorization is not None:
        environ["HTTP_AUTHORIZATION"] = authorization
    captured: dict[str, str] = {}

    def start_response(status: str, _headers: list[tuple[str, str]]) -> None:
        captured["status"] = status

    payload = b"".join(app(environ, start_response))
    if payload == b"":
        return int(captured["status"].split()[0]), None
    return int(captured["status"].split()[0]), json.loads(payload)


class HealthTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("milo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)
        self.gaia = _Recording()
        self.apollo = _Recording()
        self.app = App(self.gaia, self.apollo)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def test_healthz_does_not_call_apollo_or_gaia(self) -> None:
        status, body = _call(self.app, "GET", "/healthz", authorization=f"Bearer {SESSION}")
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertEqual(self.gaia.calls, [])
        self.assertEqual(self.apollo.calls, [])
        self.assertEqual(self.handler.messages, ["GET /healthz 200"])
        self.assertNotIn(SESSION, self.handler.messages[0])

    def test_another_method_or_route_is_refused_without_a_call(self) -> None:
        posted, posted_body = _call(self.app, "POST", "/healthz")
        self.assertEqual(posted, 405)
        self.assertEqual(posted_body["error"]["code"], "method_not_allowed")
        absent, absent_body = _call(
            self.app,
            "POST",
            "/v1/authorizations",
            {
                "patient_name": "Alex Rivera",
                "requester_notes": "Low back pain, conservative care completed.",
                "denial_reason": "Imaging is not indicated.",
            },
            authorization=f"Bearer {SESSION}",
        )
        self.assertEqual(absent, 404)
        self.assertEqual(absent_body["error"]["code"], "not_found")
        self.assertEqual(absent_body["error"]["issues"], [])
        self.assertEqual(self.gaia.calls, [])
        self.assertEqual(self.apollo.calls, [])
        logged = "\n".join(self.handler.messages)
        self.assertIn("POST /v1/authorizations 404", logged)
        self.assertNotIn(SESSION, logged)
        self.assertNotIn("Alex Rivera", logged)
        self.assertNotIn("Low back pain", logged)
        self.assertNotIn("Imaging is not indicated", logged)

    def test_the_process_serves_health(self) -> None:
        server = bind(self.app, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.load(response), {"ok": True})


class SettingsTest(unittest.TestCase):
    def test_settings_come_from_the_environment(self) -> None:
        settings = settings_from_environ(
            {
                URL_ENV: "http://gaia:8080/",
                MILO_TOKEN_ENV: TOKEN,
                APOLLO_URL_ENV: "http://apollo:8081/",
            }
        )
        self.assertEqual(settings.gaia.base_url, "http://gaia:8080")
        self.assertEqual(settings.gaia.service, "milo")
        self.assertEqual(settings.gaia.token, TOKEN)
        self.assertEqual(settings.apollo.base_url, "http://apollo:8081")
        self.assertEqual((settings.host, settings.port), ("0.0.0.0", 8082))

    def test_a_missing_value_is_named_and_not_echoed(self) -> None:
        with self.assertRaises(ValueError) as missing_gaia:
            settings_from_environ({MILO_TOKEN_ENV: TOKEN, APOLLO_URL_ENV: "http://apollo:8081"})
        self.assertEqual(str(missing_gaia.exception), f"missing {URL_ENV}")
        self.assertNotIn(TOKEN, str(missing_gaia.exception))
        with self.assertRaises(ValueError) as missing_token:
            settings_from_environ({URL_ENV: "http://gaia:8080", APOLLO_URL_ENV: "http://apollo:8081"})
        self.assertEqual(str(missing_token.exception), f"missing {MILO_TOKEN_ENV}")
        with self.assertRaises(ValueError) as missing_apollo:
            settings_from_environ({URL_ENV: "http://gaia:8080", MILO_TOKEN_ENV: TOKEN})
        self.assertEqual(str(missing_apollo.exception), f"missing {APOLLO_URL_ENV}")
        self.assertNotIn(TOKEN, str(missing_apollo.exception))
        with self.assertRaises(ValueError) as port:
            settings_from_environ(
                {
                    URL_ENV: "http://gaia:8080",
                    MILO_TOKEN_ENV: TOKEN,
                    APOLLO_URL_ENV: "http://apollo:8081",
                    PORT_ENV: "0",
                    HOST_ENV: "127.0.0.1",
                }
            )
        self.assertIn(PORT_ENV, str(port.exception))
        self.assertNotIn(TOKEN, str(port.exception))


class ResolveClientTest(unittest.TestCase):
    def test_resolve_sends_the_bearer_token_once(self) -> None:
        seen: list[Any] = []

        class _Response:
            def read(self) -> bytes:
                return b""

            def __enter__(self) -> _Response:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        def opener(request: Any, timeout: int = 30) -> Any:
            seen.append(request)
            if request.get_header("Authorization") == f"Bearer {SESSION}":
                return _Json({"user_id": "6b9f1c2a-1111-4222-8333-444455556666", "user_type": "member"})
            raise urllib.error.HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                hdrs=None,
                fp=io.BytesIO(json.dumps({"error": {"code": "session_invalid", "message": SESSION, "issues": []}}).encode()),
            )

        client = ApolloClient("http://apollo:8081/", opener)
        body = client.resolve(SESSION)
        self.assertEqual(body["user_type"], "member")
        self.assertEqual(seen[0].get_method(), "GET")
        self.assertEqual(seen[0].full_url, "http://apollo:8081/v1/sessions/current")
        self.assertEqual(seen[0].get_header("Authorization"), f"Bearer {SESSION}")
        self.assertIsNone(seen[0].data)
        with self.assertRaises(ApolloError) as refused:
            client.resolve("other-token")
        self.assertEqual(refused.exception.status, 401)
        self.assertEqual(str(refused.exception), "session_invalid")
        self.assertNotIn("other-token", json.dumps(refused.exception.body()))


class _Json:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = json.dumps(body).encode()

    def __enter__(self) -> _Json:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def read(self) -> bytes:
        return self._body
