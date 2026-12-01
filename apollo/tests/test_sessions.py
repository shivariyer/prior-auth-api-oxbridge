"""Login stores a hash for twelve hours and returns the token once."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import unittest
from datetime import datetime, timezone
from typing import Any

from gaia.client import GaiaError

from apollo.http import App

ADDRESS = " Ada@Example.com "
STORED = "ada@example.com"
USER_ID = "5e6f7081-9999-4aaa-8bbb-222233334444"
TOKEN = "example-session-token"
NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
EXPIRES = "2026-11-26T06:00:00Z"
OFFICER_PERMISSIONS = ["submit_request", "view_practice_requests", "view_clinical_note"]


class _Gaia:
    def __init__(self, users: list[dict[str, Any]], permissions: list[dict[str, Any]] | None = None) -> None:
        self.users = users
        self.permissions = permissions if permissions is not None else []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.error: GaiaError | None = None

    def select(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("select", body))
        if self.error is not None and body["table"] == "users":
            raise self.error
        if body["table"] == "permissions":
            return {"rows": self.permissions}
        return {"rows": self.users}

    def update(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("update", body))
        return {"count": 1}


def _call(app: App, method: str, path: str, body: object = None) -> tuple[int, object]:
    raw = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": str(len(raw)),
        "wsgi.input": io.BytesIO(raw),
    }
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


class LoginTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.messages = self.handler.messages
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Gaia) -> App:
        return App(gaia, clock=lambda: NOW, tokens=lambda: TOKEN)

    def test_an_account_with_no_type_gets_an_empty_permission_list(self) -> None:
        gaia = _Gaia([{"id": USER_ID, "user_type": None}])
        status, body = _call(self._app(gaia), "POST", "/v1/sessions", {"email": ADDRESS})
        digest = hashlib.sha256(TOKEN.encode("utf-8")).hexdigest()
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "token": TOKEN,
                "user_id": USER_ID,
                "user_type": None,
                "permissions": [],
                "expires_at": EXPIRES,
            },
        )
        self.assertEqual(
            gaia.calls,
            [
                (
                    "select",
                    {
                        "table": "users",
                        "columns": ["id", "user_type"],
                        "filters": [{"column": "email", "op": "eq", "value": STORED}],
                        "limit": 1,
                    },
                ),
                (
                    "update",
                    {
                        "table": "users",
                        "filters": [{"column": "id", "op": "eq", "value": USER_ID}],
                        "set": {
                            "token_hash": digest,
                            "token_expires_at": EXPIRES,
                            "session_revoked_at": None,
                        },
                        "require_count": 1,
                    },
                ),
            ],
        )
        logged = "\n".join(self.messages)
        self.assertEqual(self.messages, ["POST /v1/sessions 200"])
        self.assertNotIn(TOKEN, logged)
        self.assertNotIn(digest, logged)
        self.assertNotIn(STORED, logged)

    def test_a_typed_account_returns_the_type_permissions(self) -> None:
        gaia = _Gaia(
            [{"id": USER_ID, "user_type": "officer"}],
            [{"permissions": OFFICER_PERMISSIONS}],
        )
        status, body = _call(self._app(gaia), "POST", "/v1/sessions", {"email": STORED})
        self.assertEqual(status, 200)
        self.assertEqual(body["user_type"], "officer")
        self.assertEqual(body["permissions"], OFFICER_PERMISSIONS)
        self.assertEqual([call[0] for call in gaia.calls], ["select", "select", "update"])
        self.assertEqual(gaia.calls[1][1]["table"], "permissions")
        self.assertEqual(gaia.calls[1][1]["filters"], [{"column": "user_type", "op": "eq", "value": "officer"}])
        self.assertNotIn(TOKEN, json.dumps(gaia.calls))

    def test_an_unknown_email_does_not_write_a_session(self) -> None:
        gaia = _Gaia([])
        status, body = _call(self._app(gaia), "POST", "/v1/sessions", {"email": STORED})
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "unknown_email")
        self.assertNotIn(STORED, json.dumps(body))
        self.assertEqual([call[0] for call in gaia.calls], ["select"])
        self.assertNotIn(STORED, "\n".join(self.messages))

    def test_a_bad_email_is_refused_before_gaia(self) -> None:
        gaia = _Gaia([])
        status, body = _call(self._app(gaia), "POST", "/v1/sessions", {"email": "ada"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_email")
        self.assertEqual(gaia.calls, [])

    def test_a_missing_permission_row_does_not_store_the_token(self) -> None:
        gaia = _Gaia([{"id": USER_ID, "user_type": "officer"}], [])
        status, body = _call(self._app(gaia), "POST", "/v1/sessions", {"email": STORED})
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertEqual([call[0] for call in gaia.calls], ["select", "select"])
        self.assertNotIn(TOKEN, json.dumps(body))

    def test_an_unreachable_gaia_hides_its_text(self) -> None:
        gaia = _Gaia([{"id": USER_ID, "user_type": None}])
        gaia.error = GaiaError(0, "unavailable", "Gaia is not reachable.")
        status, body = _call(self._app(gaia), "POST", "/v1/sessions", {"email": STORED})
        self.assertEqual(status, 500)
        self.assertNotIn("reachable", json.dumps(body))
        self.assertNotIn(TOKEN, json.dumps(body))
        self.assertNotIn(STORED, json.dumps(body))

    def test_get_sessions_does_not_call_gaia(self) -> None:
        gaia = _Gaia([])
        status, body = _call(self._app(gaia), "GET", "/v1/sessions")
        self.assertEqual(status, 405)
        self.assertEqual(body["error"]["code"], "method_not_allowed")
        self.assertEqual(gaia.calls, [])
