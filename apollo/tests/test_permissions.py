"""GetPermissions returns one account to that account, or to manage_permissions."""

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

NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
EXPIRES = "2026-11-26T06:00:00Z"
OFFICER_ID = "1a2b3c4d-5555-4666-8777-888899990000"
ADMIN_ID = "4d5e6f70-8888-4999-8aaa-111122223333"
UNKNOWN_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
OFFICER_TOKEN = "example-officer-token"
ADMIN_TOKEN = "example-admin-token"
OFFICER_PERMISSIONS = ["submit_request", "view_practice_requests", "view_clinical_note"]
ADMIN_PERMISSIONS = ["view_all", "manage_permissions"]
OFFICER_PATIENTS = [
    "6b9f1c2a-1111-4222-8333-444455556666",
    "7c0e2d3b-2222-4333-8444-555566667777",
]


def _user(user_id: str, token: str, user_type: str | None) -> dict[str, Any]:
    named = user_type == "officer"
    return {
        "id": user_id,
        "name": "Maine Orthopedics" if named else "Operations Admin" if user_type == "admin" else None,
        "email": "office-maine@example.com" if named else "admin@example.com" if user_type == "admin" else "ada@example.com",
        "user_type": user_type,
        "patient_id": None,
        "practice_name": "Maine Orthopedics" if named else None,
        "timezone": "America/New_York" if named else None,
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "token_expires_at": EXPIRES,
        "session_revoked_at": None,
    }


class _Store:
    def __init__(self, users: list[dict[str, Any]]) -> None:
        self.users = users
        self.calls: list[dict[str, Any]] = []
        self.error: GaiaError | None = None

    def select(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        if self.error is not None and body["table"] == "users" and body["filters"][0]["column"] == "token_hash":
            raise self.error
        column = body["filters"][0]
        if body["table"] == "permissions":
            lists = {"officer": OFFICER_PERMISSIONS, "admin": ADMIN_PERMISSIONS}
            codes = lists.get(column["value"])
            return {"rows": [] if codes is None else [{"permissions": codes}]}
        if body["table"] == "patients":
            if column["value"] == OFFICER_ID:
                return {"rows": [{"patient_ids": OFFICER_PATIENTS}]}
            return {"rows": []}
        if column["column"] == "token_hash":
            matched = [user for user in self.users if user.get("token_hash") == column["value"]]
        elif column["column"] == "id":
            matched = [user for user in self.users if user.get("id") == column["value"]]
        else:
            matched = []
        return {"rows": matched[:1]}


def _call(app: App, method: str, path: str, *, authorization: str | None = None) -> tuple[int, object]:
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "CONTENT_LENGTH": "0",
        "wsgi.input": io.BytesIO(b""),
    }
    if authorization is not None:
        environ["HTTP_AUTHORIZATION"] = authorization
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


class GetPermissionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Store) -> App:
        return App(gaia, clock=lambda: NOW)

    def test_the_account_reads_itself(self) -> None:
        gaia = _Store([_user(OFFICER_ID, OFFICER_TOKEN, "officer")])
        path = f"/v1/users/{OFFICER_ID.upper()}/permissions"
        status, body = _call(
            self._app(gaia),
            "GET",
            path,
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
                "patient_id": None,
                "practice_name": "Maine Orthopedics",
                "timezone": "America/New_York",
                "patient_ids": OFFICER_PATIENTS,
            },
        )
        self.assertEqual([call["table"] for call in gaia.calls], ["users", "permissions", "patients"])
        self.assertEqual(gaia.calls[0]["filters"][0]["column"], "token_hash")
        self.assertEqual(gaia.calls[0]["filters"][0]["value"], hashlib.sha256(OFFICER_TOKEN.encode("utf-8")).hexdigest())
        self.assertNotIn(OFFICER_TOKEN, json.dumps(gaia.calls))
        self.assertEqual(self.handler.messages, [f"GET {path} 200"])
        logged = self.handler.messages[0]
        self.assertNotIn(OFFICER_TOKEN, logged)
        self.assertNotIn("office-maine@example.com", logged)

    def test_manage_permissions_reads_another_account(self) -> None:
        gaia = _Store(
            [
                _user(ADMIN_ID, ADMIN_TOKEN, "admin"),
                _user(OFFICER_ID, OFFICER_TOKEN, "officer"),
            ]
        )
        status, body = _call(
            self._app(gaia),
            "GET",
            f"/v1/users/{OFFICER_ID}/permissions",
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["user_id"], OFFICER_ID)
        self.assertEqual(body["permissions"], OFFICER_PERMISSIONS)
        self.assertEqual(body["patient_ids"], OFFICER_PATIENTS)
        self.assertEqual(
            [(call["table"], call["filters"][0]["column"]) for call in gaia.calls],
            [
                ("users", "token_hash"),
                ("users", "id"),
                ("permissions", "user_type"),
                ("permissions", "user_type"),
                ("patients", "doctor_id"),
            ],
        )
        self.assertEqual(gaia.calls[1]["filters"][0]["value"], OFFICER_ID)
        permission_types = [call["filters"][0]["value"] for call in gaia.calls if call["table"] == "permissions"]
        self.assertEqual(permission_types, ["admin", "officer"])
        self.assertNotIn(ADMIN_TOKEN, json.dumps(gaia.calls))

    def test_another_account_is_forbidden_and_an_unknown_id_is_not_a_permission_read(self) -> None:
        gaia = _Store(
            [
                _user(OFFICER_ID, OFFICER_TOKEN, "officer"),
                _user(ADMIN_ID, ADMIN_TOKEN, "admin"),
            ]
        )
        status, body = _call(
            self._app(gaia),
            "GET",
            f"/v1/users/{ADMIN_ID}/permissions",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "permission_denied")
        self.assertEqual(body["error"]["message"], "You cannot view this account.")
        self.assertNotIn("admin@example.com", json.dumps(body))
        self.assertEqual([call["table"] for call in gaia.calls], ["users", "users", "permissions"])
        self.assertEqual(gaia.calls[-1]["filters"][0]["value"], "officer")

        missing = _Store([_user(OFFICER_ID, OFFICER_TOKEN, "officer")])
        unknown, unknown_body = _call(
            self._app(missing),
            "GET",
            f"/v1/users/{UNKNOWN_ID}/permissions",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(unknown, 404)
        self.assertEqual(unknown_body["error"]["code"], "unknown_user")
        self.assertEqual([call["table"] for call in missing.calls], ["users", "users"])

    def test_a_bad_session_or_path_does_not_read_the_account(self) -> None:
        gaia = _Store([_user(OFFICER_ID, OFFICER_TOKEN, "officer")])
        missing, missing_body = _call(self._app(gaia), "GET", f"/v1/users/{OFFICER_ID}/permissions")
        self.assertEqual(missing, 401)
        self.assertEqual(missing_body["error"]["code"], "session_invalid")
        self.assertEqual(gaia.calls, [])

        revoked = _user(OFFICER_ID, OFFICER_TOKEN, "officer")
        revoked["session_revoked_at"] = "2026-11-25T17:00:00Z"
        closed = _Store([revoked])
        status, body = _call(
            self._app(closed),
            "GET",
            f"/v1/users/{OFFICER_ID}/permissions",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "session_invalid")
        self.assertEqual([call["filters"][0]["column"] for call in closed.calls], ["token_hash"])

        shape, shape_body = _call(
            self._app(gaia),
            "GET",
            "/v1/users/not-a-uuid/permissions",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(shape, 404)
        self.assertEqual(shape_body["error"]["code"], "not_found")
        self.assertEqual(gaia.calls, [])

        posted, posted_body = _call(
            self._app(gaia),
            "POST",
            f"/v1/users/{OFFICER_ID}/permissions",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(posted, 405)
        self.assertEqual(posted_body["error"]["code"], "method_not_allowed")
        self.assertEqual(gaia.calls, [])

    def test_a_gaia_failure_hides_the_token(self) -> None:
        gaia = _Store([_user(OFFICER_ID, OFFICER_TOKEN, "officer")])
        gaia.error = GaiaError(0, "unavailable", "Gaia is not reachable.")
        status, body = _call(
            self._app(gaia),
            "GET",
            f"/v1/users/{OFFICER_ID}/permissions",
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn(OFFICER_TOKEN, json.dumps(body))
        self.assertNotIn("reachable", json.dumps(body))
