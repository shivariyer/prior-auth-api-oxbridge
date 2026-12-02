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
    parsed = None if payload == b"" else json.loads(payload)
    return int(captured["status"].split()[0]), parsed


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
                        "columns": ["id", "user_type", "disabled_at"],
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

    def test_a_disabled_account_does_not_replace_the_session(self) -> None:
        gaia = _Gaia([{"id": USER_ID, "user_type": None, "disabled_at": "2026-11-25T17:00:00Z"}])
        status, body = _call(self._app(gaia), "POST", "/v1/sessions", {"email": STORED})
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "account_disabled")
        self.assertEqual(body["error"]["message"], "This account is disabled.")
        self.assertEqual([call[0] for call in gaia.calls], ["select"])
        self.assertNotIn(TOKEN, json.dumps(body))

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


OFFICER_ID = "1a2b3c4d-5555-4666-8777-888899990000"
OFFICER_TOKEN = "example-officer-token"
OFFICER_PATIENTS = [
    "6b9f1c2a-1111-4222-8333-444455556666",
    "7c0e2d3b-2222-4333-8444-555566667777",
]


def _officer() -> dict[str, Any]:
    return {
        "id": OFFICER_ID,
        "name": "Maine Orthopedics",
        "email": "office-maine@example.com",
        "user_type": "officer",
        "practice_name": "Maine Orthopedics",
        "timezone": "America/New_York",
        "token_expires_at": EXPIRES,
        "session_revoked_at": None,
    }


class _Directory:
    def __init__(self, user: dict[str, Any] | None, permissions: list[dict[str, Any]], patients: list[dict[str, Any]]) -> None:
        self.user = user
        self.permissions = permissions
        self.patients = patients
        self.calls: list[dict[str, Any]] = []
        self.error: GaiaError | None = None

    def select(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        if self.error is not None and body["table"] == "users":
            raise self.error
        if body["table"] == "permissions":
            return {"rows": self.permissions}
        if body["table"] == "patients":
            return {"rows": self.patients}
        digest = hashlib.sha256(OFFICER_TOKEN.encode("utf-8")).hexdigest()
        if self.user is not None and body["filters"][0]["value"] == digest:
            return {"rows": [self.user]}
        return {"rows": []}

    def update(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        return {"count": 1}


class ResolveSessionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.messages = self.handler.messages
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Directory) -> App:
        return App(gaia, clock=lambda: NOW)

    def test_a_live_session_returns_the_permissions_body(self) -> None:
        gaia = _Directory(_officer(), [{"permissions": OFFICER_PERMISSIONS}], [{"patient_ids": OFFICER_PATIENTS}])
        status, body = _call(
            self._app(gaia),
            "GET",
            "/v1/sessions/current",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "user_id": OFFICER_ID,
                "name": "Maine Orthopedics",
                "email": "office-maine@example.com",
                "user_type": "officer",
                "permissions": OFFICER_PERMISSIONS,
                "practice_name": "Maine Orthopedics",
                "timezone": "America/New_York",
                "patient_ids": OFFICER_PATIENTS,
            },
        )
        digest = hashlib.sha256(OFFICER_TOKEN.encode("utf-8")).hexdigest()
        self.assertEqual(gaia.calls[0]["filters"], [{"column": "token_hash", "op": "eq", "value": digest}])
        self.assertEqual([call["table"] for call in gaia.calls], ["users", "permissions", "patients"])
        self.assertNotIn(OFFICER_TOKEN, json.dumps(gaia.calls))
        logged = "\n".join(self.messages)
        self.assertEqual(self.messages, ["GET /v1/sessions/current 200"])
        self.assertNotIn(OFFICER_TOKEN, logged)
        self.assertNotIn("office-maine@example.com", logged)

    def test_an_account_with_no_list_returns_an_empty_patient_list(self) -> None:
        user = _officer()
        user["user_type"] = None
        user["name"] = None
        user["practice_name"] = None
        user["timezone"] = None
        gaia = _Directory(user, [], [])
        status, body = _call(self._app(gaia), "GET", "/v1/sessions/current", authorization="bearer " + OFFICER_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(body["user_type"], None)
        self.assertEqual(body["permissions"], [])
        self.assertEqual(body["patient_ids"], [])
        self.assertEqual([call["table"] for call in gaia.calls], ["users", "patients"])

    def test_a_missing_revoked_or_expired_token_is_the_same_refusal(self) -> None:
        gaia = _Directory(_officer(), [{"permissions": OFFICER_PERMISSIONS}], [{"patient_ids": OFFICER_PATIENTS}])
        missing, missing_body = _call(self._app(gaia), "GET", "/v1/sessions/current")
        self.assertEqual(missing, 401)
        self.assertEqual(missing_body["error"]["code"], "session_invalid")
        self.assertEqual(gaia.calls, [])

        unknown, unknown_body = _call(
            self._app(gaia),
            "GET",
            "/v1/sessions/current",
            authorization="Bearer someone-else",
        )
        self.assertEqual(unknown, 401)
        self.assertEqual(unknown_body, missing_body)
        self.assertEqual(len(gaia.calls), 1)
        self.assertNotIn("someone-else", json.dumps(gaia.calls))

        revoked_user = _officer()
        revoked_user["session_revoked_at"] = "2026-11-25T19:00:00Z"
        revoked = _Directory(revoked_user, [{"permissions": OFFICER_PERMISSIONS}], [{"patient_ids": OFFICER_PATIENTS}])
        status, body = _call(self._app(revoked), "GET", "/v1/sessions/current", authorization=f"Bearer {OFFICER_TOKEN}")
        self.assertEqual((status, body), (401, missing_body))
        self.assertEqual([call["table"] for call in revoked.calls], ["users"])

        expired_user = _officer()
        expired_user["token_expires_at"] = "2026-11-25T18:00:00Z"
        expired = _Directory(expired_user, [{"permissions": OFFICER_PERMISSIONS}], [{"patient_ids": OFFICER_PATIENTS}])
        at_expiry, at_expiry_body = _call(
            self._app(expired),
            "GET",
            "/v1/sessions/current",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual((at_expiry, at_expiry_body), (401, missing_body))
        self.assertEqual([call["table"] for call in expired.calls], ["users"])
        self.assertNotIn(OFFICER_TOKEN, "\n".join(self.messages))

    def test_a_gaia_failure_hides_the_token(self) -> None:
        gaia = _Directory(_officer(), [], [])
        gaia.error = GaiaError(0, "unavailable", "Gaia is not reachable.")
        status, body = _call(self._app(gaia), "GET", "/v1/sessions/current", authorization=f"Bearer {OFFICER_TOKEN}")
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn(OFFICER_TOKEN, json.dumps(body))
        self.assertNotIn("reachable", json.dumps(body))

    def test_posting_to_the_current_session_does_not_call_gaia(self) -> None:
        gaia = _Directory(_officer(), [], [])
        status, body = _call(self._app(gaia), "POST", "/v1/sessions/current", authorization=f"Bearer {OFFICER_TOKEN}")
        self.assertEqual(status, 405)
        self.assertEqual(body["error"]["code"], "method_not_allowed")
        self.assertEqual(gaia.calls, [])
        self.assertNotIn(OFFICER_TOKEN, "\n".join(self.messages))


class LogoutTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.messages = self.handler.messages
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Directory) -> App:
        return App(gaia, clock=lambda: NOW)

    def test_logout_sets_revoked_at_and_leaves_the_hash(self) -> None:
        gaia = _Directory(_officer(), [], [])
        status, body = _call(self._app(gaia), "DELETE", "/v1/sessions/current", authorization=f"Bearer {OFFICER_TOKEN}")
        self.assertEqual((status, body), (204, None))
        digest = hashlib.sha256(OFFICER_TOKEN.encode("utf-8")).hexdigest()
        self.assertEqual(gaia.calls[0]["filters"], [{"column": "token_hash", "op": "eq", "value": digest}])
        self.assertEqual(
            gaia.calls[1],
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": OFFICER_ID}],
                "set": {"session_revoked_at": "2026-11-25T18:00:00Z"},
                "require_count": 1,
            },
        )
        self.assertNotIn("token_hash", gaia.calls[1]["set"])
        self.assertNotIn(OFFICER_TOKEN, json.dumps(gaia.calls))
        self.assertEqual(self.messages, ["DELETE /v1/sessions/current 204"])
        self.assertNotIn(OFFICER_TOKEN, self.messages[0])

    def test_a_revoked_or_missing_token_is_not_written_again(self) -> None:
        revoked_user = _officer()
        revoked_user["session_revoked_at"] = "2026-11-25T17:00:00Z"
        gaia = _Directory(revoked_user, [], [])
        status, body = _call(self._app(gaia), "DELETE", "/v1/sessions/current", authorization=f"Bearer {OFFICER_TOKEN}")
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "session_invalid")
        self.assertEqual(len(gaia.calls), 1)
        self.assertNotIn("update", json.dumps(gaia.calls))

        missing, missing_body = _call(self._app(_Directory(None, [], [])), "DELETE", "/v1/sessions/current")
        self.assertEqual(missing, 401)
        self.assertEqual(missing_body["error"]["code"], "session_invalid")

        unknown_gaia = _Directory(_officer(), [], [])
        unknown, unknown_body = _call(
            self._app(unknown_gaia),
            "DELETE",
            "/v1/sessions/current",
            authorization="Bearer unknown-token",
        )
        self.assertEqual(unknown, 401)
        self.assertEqual(unknown_body["error"]["code"], "session_invalid")
        self.assertEqual(len(unknown_gaia.calls), 1)
        self.assertNotIn("update", json.dumps(unknown_gaia.calls))
        self.assertNotIn("unknown-token", json.dumps(unknown_gaia.calls))

        disabled_user = _officer()
        disabled_user["disabled_at"] = "2026-11-25T17:00:00Z"
        disabled_user["session_revoked_at"] = "2026-11-25T17:00:00Z"
        disabled = _Directory(disabled_user, [], [])
        refused, refused_body = _call(
            self._app(disabled),
            "DELETE",
            "/v1/sessions/current",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(refused, 403)
        self.assertEqual(refused_body["error"]["code"], "account_disabled")
        self.assertEqual(len(disabled.calls), 1)

    def test_the_empty_response_has_no_json_type(self) -> None:
        gaia = _Directory(_officer(), [], [])
        app = self._app(gaia)
        captured: dict[str, object] = {}

        def start_response(status: str, headers: list[tuple[str, str]]) -> None:
            captured["status"] = status
            captured["headers"] = headers

        payload = b"".join(
            app(
                {
                    "REQUEST_METHOD": "DELETE",
                    "PATH_INFO": "/v1/sessions/current",
                    "HTTP_AUTHORIZATION": f"Bearer {OFFICER_TOKEN}",
                    "CONTENT_LENGTH": "0",
                    "wsgi.input": io.BytesIO(b""),
                },
                start_response,
            )
        )
        self.assertEqual(payload, b"")
        self.assertEqual(captured["status"], "204 No Content")
        self.assertEqual(captured["headers"], [("Content-Length", "0")])
