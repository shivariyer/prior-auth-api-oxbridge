"""CreateAccount trims the email and inserts a user with no type and no links."""

from __future__ import annotations

import io
import json
import logging
import threading
import unittest
import urllib.request
from typing import Any

from gaia.auth import APOLLO_TOKEN_ENV
from gaia.client import URL_ENV, GaiaError

from apollo.http import HOST_ENV, PORT_ENV, App, bind, settings_from_environ

TOKEN = "local-apollo-token"
ADDRESS = " Ada@Example.com "
STORED = "ada@example.com"
USER_ID = "5e6f7081-9999-4aaa-8bbb-222233334444"


class _Gaia:
    def __init__(self, result: dict[str, Any] | None = None, error: GaiaError | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = result if result is not None else {"rows": [_row()]}
        self.error = error

    def insert(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        if self.error is not None:
            raise self.error
        return self.result


def _row(**extra: Any) -> dict[str, Any]:
    row = {
        "id": USER_ID,
        "email": STORED,
        "name": None,
        "user_type": None,
        "patient_id": None,
        "practice_name": None,
        "timezone": None,
        "token_hash": None,
    }
    row.update(extra)
    return row


def _call(
    app: App,
    method: str,
    path: str,
    body: object = None,
    *,
    token: str | None = None,
    content_length: str | None = None,
) -> tuple[int, object]:
    raw = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "SCRIPT_NAME": "",
        "QUERY_STRING": "",
        "SERVER_NAME": "apollo",
        "SERVER_PORT": "8081",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        "wsgi.input": io.BytesIO(raw),
        "wsgi.errors": io.StringIO(),
        "wsgi.multithread": False,
        "wsgi.multiprocess": False,
        "wsgi.run_once": False,
        "CONTENT_LENGTH": content_length if content_length is not None else str(len(raw)),
    }
    if token is not None:
        environ["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    captured: dict[str, str] = {}

    def start_response(status: str, _headers: list[tuple[str, str]]) -> None:
        captured["status"] = status

    payload = b"".join(app(environ, start_response))
    return int(captured["status"].split()[0]), json.loads(payload)


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


class CreateAccountTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.messages = self.handler.messages
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)
        self.gaia = _Gaia()
        self.app = App(self.gaia)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def test_healthz_does_not_call_gaia(self) -> None:
        status, body = _call(self.app, "GET", "/healthz")
        self.assertEqual((status, body), (200, {"ok": True}))
        self.assertEqual(self.gaia.calls, [])
        self.assertEqual(self.messages, ["GET /healthz 200"])

    def test_an_account_is_created_without_a_session(self) -> None:
        status, body = _call(self.app, "POST", "/v1/accounts", {"email": ADDRESS}, token="end-user-token")
        self.assertEqual(status, 201)
        self.assertEqual(body, {"user_id": USER_ID, "email": STORED})
        self.assertEqual(
            self.gaia.calls,
            [
                {
                    "table": "users",
                    "rows": [
                        {
                            "email": STORED,
                            "name": None,
                            "user_type": None,
                            "patient_id": None,
                            "practice_name": None,
                            "timezone": None,
                        }
                    ],
                }
            ],
        )
        self.assertEqual(self.messages, ["POST /v1/accounts 201"])
        self.assertNotIn(STORED, self.messages[0])
        self.assertNotIn("end-user-token", self.messages[0])

    def test_a_bad_email_is_refused_before_gaia(self) -> None:
        cases = (
            {},
            {"email": "  "},
            {"email": "ada"},
            {"email": "ada@example"},
            {"email": "Ada @example.com"},
            {"email": 1},
            {"email": None},
            [],
        )
        for body in cases:
            with self.subTest(body=body):
                status, response = _call(self.app, "POST", "/v1/accounts", body)
                self.assertEqual(status, 400)
                self.assertEqual(response["error"]["code"], "invalid_email")
                self.assertEqual(response["error"]["issues"], [])
        self.assertEqual(self.gaia.calls, [])

        extra, extra_body = _call(
            self.app,
            "POST",
            "/v1/accounts",
            {"email": STORED, "user_type": "admin", "name": "Secret Name"},
        )
        self.assertEqual(extra, 400)
        self.assertEqual(extra_body["error"]["message"], "unexpected field name")
        self.assertNotIn("Secret Name", json.dumps(extra_body))
        self.assertNotIn("admin", json.dumps(extra_body))
        self.assertEqual(self.gaia.calls, [])

        malformed, malformed_body = _call(self.app, "POST", "/v1/accounts", b"{not json")
        self.assertEqual(malformed, 400)
        self.assertEqual(malformed_body["error"]["message"], "The request body is not valid JSON.")

    def test_a_duplicate_email_is_already_registered(self) -> None:
        self.gaia.error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "users_email_unique",
        )
        status, body = _call(self.app, "POST", "/v1/accounts", {"email": STORED})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "email_already_registered")
        self.assertNotIn("constraint", body["error"])
        self.assertNotIn(STORED, json.dumps(body))
        self.assertNotIn(STORED, "\n".join(self.messages))

    def test_an_unreachable_gaia_hides_its_text(self) -> None:
        self.gaia.error = GaiaError(0, "unavailable", "Gaia is not reachable.")
        status, body = _call(self.app, "POST", "/v1/accounts", {"email": STORED})
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn("reachable", body["error"]["message"])
        self.assertNotIn(STORED, json.dumps(body))

    def test_other_routes_do_not_call_gaia(self) -> None:
        missing, missing_body = _call(self.app, "GET", "/v1/accounts")
        self.assertEqual(missing, 405)
        self.assertEqual(missing_body["error"]["code"], "method_not_allowed")
        absent, absent_body = _call(self.app, "POST", "/v1/sessions/current", {"email": STORED})
        self.assertEqual(absent, 404)
        self.assertEqual(absent_body["error"]["code"], "not_found")
        self.assertEqual(self.gaia.calls, [])
        self.assertNotIn(STORED, "\n".join(self.messages))

    def test_the_process_serves_health_and_create_account(self) -> None:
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

        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/accounts",
            data=json.dumps({"email": ADDRESS}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 201)
            self.assertEqual(json.load(response), {"user_id": USER_ID, "email": STORED})


class SettingsTest(unittest.TestCase):
    def test_settings_come_from_the_environment(self) -> None:
        settings = settings_from_environ({URL_ENV: "http://gaia:8080/", APOLLO_TOKEN_ENV: TOKEN})
        self.assertEqual(settings.gaia.base_url, "http://gaia:8080")
        self.assertEqual(settings.gaia.service, "apollo")
        self.assertEqual(settings.gaia.token, TOKEN)
        self.assertEqual((settings.host, settings.port), ("0.0.0.0", 8081))

    def test_a_missing_token_or_a_bad_port_is_named(self) -> None:
        with self.assertRaises(ValueError) as missing:
            settings_from_environ({APOLLO_TOKEN_ENV: "secret-token"})
        self.assertEqual(str(missing.exception), f"missing {URL_ENV}")
        self.assertNotIn("secret-token", str(missing.exception))
        with self.assertRaises(ValueError) as port:
            settings_from_environ(
                {URL_ENV: "http://gaia:8080", APOLLO_TOKEN_ENV: TOKEN, PORT_ENV: "0", HOST_ENV: "127.0.0.1"}
            )
        self.assertIn(PORT_ENV, str(port.exception))
