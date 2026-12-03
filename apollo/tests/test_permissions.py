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


MEMBER_ID = "6b9f1c2a-1111-4222-8333-444455556666"
OTHER_ID = "7c0e2d3b-2222-4333-8444-555566667777"
PLAIN_ID = "9e2a4f5d-4444-4555-8666-777788889999"


class _Grants:
    def __init__(
        self,
        users: list[dict[str, Any]],
        patients: dict[str, list[str]] | None = None,
        covered: set[str] | None = None,
    ) -> None:
        self.users = users
        self.patients = {} if patients is None else patients
        self.covered = set() if covered is None else covered
        self.calls: list[dict[str, Any]] = []
        self.write_error: GaiaError | None = None

    def select(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        item = body["filters"][0]
        if body["table"] == "permissions":
            lists = {
                "member": ["view_own_requests"],
                "officer": OFFICER_PERMISSIONS,
                "reviewer": ["view_queue", "decide_request"],
                "admin": ADMIN_PERMISSIONS,
            }
            codes = lists.get(item["value"])
            return {"rows": [] if codes is None else [{"permissions": codes}]}
        if body["table"] == "patients":
            patient_ids = self.patients.get(item["value"])
            return {"rows": [] if patient_ids is None else [{"patient_ids": patient_ids}]}
        if body["table"] == "patient_health_coverage":
            if item["op"] == "eq":
                rows = [{"patient_id": item["value"]}] if item["value"] in self.covered else []
            else:
                rows = [{"patient_id": patient_id} for patient_id in item["value"] if patient_id in self.covered]
            return {"rows": rows}
        if item["op"] == "in":
            wanted = set(item["value"])
            return {
                "rows": [
                    {"id": user["id"], "user_type": user.get("user_type")}
                    for user in self.users
                    if user.get("id") in wanted
                ]
            }
        if item["column"] == "token_hash":
            matched = [user for user in self.users if user.get("token_hash") == item["value"]]
        elif item["column"] == "id":
            matched = [user for user in self.users if user.get("id") == item["value"]]
        else:
            matched = []
        return {"rows": matched[:1]}

    def transaction(self, operations: list[dict[str, Any]]) -> dict[str, Any]:
        self.calls.append({"operations": operations})
        if self.write_error is not None:
            raise self.write_error
        for operation in operations:
            if operation["op"] == "update" and operation["table"] == "users":
                for user in self.users:
                    if user.get("id") == operation["filters"][0]["value"]:
                        user.update(operation["set"])
            elif operation["op"] == "insert" and operation["table"] == "patients":
                row = operation["rows"][0]
                self.patients[row["doctor_id"]] = list(row["patient_ids"])
            elif operation["op"] == "update" and operation["table"] == "patients":
                self.patients[operation["filters"][0]["value"]] = list(operation["set"]["patient_ids"])
            elif operation["op"] == "delete" and operation["table"] == "patients":
                self.patients.pop(operation["filters"][0]["value"], None)
        return {"results": [{"count": 1} for _operation in operations]}


class SetPermissionsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Grants) -> App:
        return App(gaia, clock=lambda: NOW)

    def _directory(self, *, covered: set[str] | None = None, patients: dict[str, list[str]] | None = None) -> _Grants:
        return _Grants(
            [
                _user(ADMIN_ID, ADMIN_TOKEN, "admin"),
                _user(OFFICER_ID, OFFICER_TOKEN, "officer"),
                _user(MEMBER_ID, "member-token", "member"),
                _user(OTHER_ID, "other-token", "member"),
                _user(PLAIN_ID, "plain-token", "member"),
            ],
            {} if patients is None else patients,
            {MEMBER_ID, OTHER_ID} if covered is None else covered,
        )

    def test_an_admin_sets_an_officer_and_a_reviewer_with_no_patients(self) -> None:
        gaia = self._directory()
        status, body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{PLAIN_ID.upper()}/permissions",
            {
                "user_type": "officer",
                "practice_name": " Maine Orthopedics ",
                "timezone": " America/New_York ",
                "patient_ids": [MEMBER_ID.upper(), OTHER_ID],
            },
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["user_id"], PLAIN_ID)
        self.assertEqual(body["user_type"], "officer")
        self.assertEqual(body["permissions"], OFFICER_PERMISSIONS)
        self.assertEqual(body["practice_name"], "Maine Orthopedics")
        self.assertEqual(body["timezone"], "America/New_York")
        self.assertEqual(body["patient_ids"], [MEMBER_ID, OTHER_ID])
        self.assertNotIn(ADMIN_TOKEN, json.dumps(body))
        self.assertNotIn(ADMIN_TOKEN, self.handler.messages[-1])
        writes = gaia.calls[-4]["operations"]
        self.assertEqual(writes[0]["set"]["user_type"], "officer")
        self.assertNotIn("token_hash", writes[0]["set"])
        self.assertEqual(writes[1]["op"], "insert")
        self.assertEqual(writes[1]["rows"][0]["patient_ids"], [MEMBER_ID, OTHER_ID])

        reviewer, reviewer_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{PLAIN_ID}/permissions",
            {"user_type": "reviewer", "patient_ids": []},
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(reviewer, 200)
        self.assertEqual(reviewer_body["user_type"], "reviewer")
        self.assertEqual(reviewer_body["permissions"], ["view_queue", "decide_request"])
        self.assertEqual(reviewer_body["practice_name"], None)
        self.assertEqual(reviewer_body["patient_ids"], [])
        self.assertEqual(gaia.calls[-4]["operations"][1]["op"], "update")
        self.assertEqual(gaia.calls[-4]["operations"][1]["set"], {"patient_ids": []})

    def test_leaving_officer_removes_the_patient_list(self) -> None:
        gaia = self._directory(patients={OFFICER_ID: [MEMBER_ID]})
        status, body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{OFFICER_ID}/permissions",
            {"user_type": "member"},
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["user_type"], "member")
        self.assertEqual(body["permissions"], ["view_own_requests"])
        self.assertEqual(body["practice_name"], None)
        self.assertEqual(body["timezone"], None)
        self.assertEqual(body["patient_ids"], [])
        self.assertEqual(gaia.calls[-4]["operations"][1]["op"], "delete")
        self.assertNotIn(OFFICER_ID, gaia.patients)

    def test_a_bad_body_or_another_caller_is_refused(self) -> None:
        gaia = self._directory(covered={MEMBER_ID, OTHER_ID, PLAIN_ID}, patients={OFFICER_ID: [MEMBER_ID]})
        typed, typed_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{PLAIN_ID}/permissions",
            {"user_type": "auditor"},
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(typed, 400)
        self.assertEqual(typed_body["error"]["code"], "invalid_permissions")
        self.assertNotIn("auditor", json.dumps(typed_body))

        linked, linked_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{PLAIN_ID}/permissions",
            {"user_type": "member", "patient_ids": []},
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(linked, 400)
        self.assertEqual(linked_body["error"]["message"], "A member or an admin has no patient list.")

        repeated, repeated_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{PLAIN_ID}/permissions",
            {"user_type": "officer", "practice_name": "Maine", "timezone": "America/New_York", "patient_ids": [MEMBER_ID, MEMBER_ID]},
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(repeated, 400)
        self.assertNotIn(MEMBER_ID, json.dumps(repeated_body))
        self.assertNotIn("operations", gaia.calls[-1])

        stranger, stranger_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{PLAIN_ID}/permissions",
            {"user_type": "member"},
            authorization=f"Bearer {OFFICER_TOKEN}",
        )
        self.assertEqual(stranger, 403)
        self.assertEqual(stranger_body["error"]["code"], "permission_denied")
        self.assertNotIn(PLAIN_ID, json.dumps(gaia.calls[-2:]))

        unknown, unknown_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{UNKNOWN_ID}/permissions",
            {"user_type": "member"},
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(unknown, 404)
        self.assertEqual(unknown_body["error"]["code"], "unknown_user")

        absent, absent_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{OFFICER_ID}/permissions",
            {
                "user_type": "officer",
                "practice_name": "Maine Orthopedics",
                "timezone": "America/New_York",
                "patient_ids": [UNKNOWN_ID],
            },
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(absent, 404)
        self.assertEqual(absent_body["error"]["message"], "This patient does not exist.")
        self.assertNotIn(UNKNOWN_ID, json.dumps(absent_body))

        bare = _user(PLAIN_ID, "plain-token", "member")
        uncovered = _Grants(
            [_user(ADMIN_ID, ADMIN_TOKEN, "admin"), bare, _user(MEMBER_ID, "member-token", "member")],
            covered=set(),
        )
        listed, listed_body = _call(
            self._app(uncovered),
            "PUT",
            f"/v1/users/{PLAIN_ID}/permissions",
            {
                "user_type": "reviewer",
                "patient_ids": [MEMBER_ID],
            },
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(listed, 200)
        self.assertEqual(listed_body["patient_ids"], [MEMBER_ID])
        self.assertEqual(uncovered.patients[PLAIN_ID], [MEMBER_ID])

        other_role, other_role_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{OFFICER_ID}/permissions",
            {
                "user_type": "reviewer",
                "patient_ids": [ADMIN_ID],
            },
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(other_role, 400)
        self.assertEqual(other_role_body["error"]["code"], "invalid_permissions")
        self.assertEqual(other_role_body["error"]["message"], "Each patient is a member account.")
        self.assertNotIn(ADMIN_ID, json.dumps(other_role_body))
        self.assertNotIn("operations", gaia.calls[-1])

        stayed, stayed_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{PLAIN_ID}/permissions",
            {
                "user_type": "officer",
                "practice_name": "Maine Orthopedics",
                "timezone": "America/New_York",
                "patient_ids": [],
            },
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(stayed, 409)
        self.assertEqual(stayed_body["error"]["message"], "This member has a coverage row, so the type stays member.")
        self.assertEqual(gaia.users[-1]["user_type"], "member")

        gaia.write_error = GaiaError(409, "constraint_violation", "The statement violates a constraint.", "coverage_member")
        raced, raced_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/users/{OFFICER_ID}/permissions",
            {"user_type": "admin"},
            authorization=f"Bearer {ADMIN_TOKEN}",
        )
        self.assertEqual(raced, 409)
        self.assertEqual(raced_body["error"]["code"], "account_in_use")
        self.assertNotIn("coverage_member", json.dumps(raced_body))
