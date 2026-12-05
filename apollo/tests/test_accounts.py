"""CreateAccount stores a member. UpdateAccount, coverage, and delete follow the same session rules."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import threading
import unittest
import urllib.request
from datetime import datetime, timezone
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
        "name": "Ada Lovelace",
        "user_type": "member",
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
    parsed = None if payload == b"" else json.loads(payload)
    return int(captured["status"].split()[0]), parsed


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
        status, body = _call(self.app, "POST", "/v1/accounts", {"name": " Ada Lovelace ", "email": ADDRESS})
        self.assertEqual(status, 201)
        self.assertEqual(
            body,
            {"user_id": USER_ID, "name": "Ada Lovelace", "email": STORED, "user_type": "member"},
        )
        self.assertEqual(
            self.gaia.calls,
            [
                {
                    "table": "users",
                    "rows": [
                        {
                            "email": STORED,
                            "name": "Ada Lovelace",
                            "user_type": "member",
                            "practice_name": None,
                            "timezone": None,
                        }
                    ],
                }
            ],
        )
        self.assertEqual(self.messages, ["POST /v1/accounts 201"])
        self.assertNotIn(STORED, self.messages[0])
        self.assertNotIn("Ada Lovelace", self.messages[0])

    def test_a_bad_email_is_refused_before_gaia(self) -> None:
        named = {"name": "Ada Lovelace"}
        for body in (
            {**named, "email": "  "},
            {**named, "email": "ada"},
            {**named, "email": "ada@example"},
            {**named, "email": "Ada @example.com"},
            {**named, "email": 1},
            {**named, "email": None},
        ):
            with self.subTest(body=body):
                status, response = _call(self.app, "POST", "/v1/accounts", body)
                self.assertEqual(status, 400)
                self.assertEqual(response["error"]["code"], "invalid_email")
                self.assertEqual(response["error"]["issues"], [])
        for body in ({}, {"email": STORED}, {"name": "  "}, {"name": 1}):
            with self.subTest(body=body):
                status, response = _call(self.app, "POST", "/v1/accounts", body)
                self.assertEqual(status, 400)
                self.assertEqual(response["error"]["code"], "invalid_name")
        shape, shape_body = _call(self.app, "POST", "/v1/accounts", [])
        self.assertEqual(shape, 400)
        self.assertEqual(shape_body["error"]["code"], "invalid_account")
        self.assertEqual(self.gaia.calls, [])

        extra, extra_body = _call(
            self.app,
            "POST",
            "/v1/accounts",
            {"email": STORED, "name": "Ada Lovelace", "note": "Secret Name"},
        )
        self.assertEqual(extra, 400)
        self.assertEqual(extra_body["error"]["code"], "invalid_account")
        self.assertEqual(extra_body["error"]["message"], "unexpected field note")
        self.assertNotIn("Secret Name", json.dumps(extra_body))
        typed, typed_body = _call(
            self.app,
            "POST",
            "/v1/accounts",
            {"name": "Ada Lovelace", "email": STORED, "user_type": "admin"},
        )
        self.assertEqual(typed, 400)
        self.assertEqual(typed_body["error"]["message"], "unexpected field user_type")
        self.assertNotIn("admin", typed_body["error"]["message"])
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
        status, body = _call(self.app, "POST", "/v1/accounts", {"name": "Ada Lovelace", "email": STORED})
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "email_already_registered")
        self.assertNotIn("constraint", body["error"])
        self.assertNotIn(STORED, json.dumps(body))
        self.assertNotIn(STORED, "\n".join(self.messages))

    def test_an_unreachable_gaia_hides_its_text(self) -> None:
        self.gaia.error = GaiaError(0, "unavailable", "Gaia is not reachable.")
        status, body = _call(self.app, "POST", "/v1/accounts", {"name": "Ada Lovelace", "email": STORED})
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn("reachable", body["error"]["message"])
        self.assertNotIn(STORED, json.dumps(body))

    def test_other_routes_do_not_call_gaia(self) -> None:
        missing, missing_body = _call(self.app, "GET", "/v1/accounts")
        self.assertEqual(missing, 405)
        self.assertEqual(missing_body["error"]["code"], "method_not_allowed")
        absent, absent_body = _call(self.app, "POST", "/v1/no-such-route", {"email": STORED})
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
            data=json.dumps({"name": "Ada Lovelace", "email": ADDRESS}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 201)
            self.assertEqual(
                json.load(response),
                {"user_id": USER_ID, "name": "Ada Lovelace", "email": STORED, "user_type": "member"},
            )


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


NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
EXPIRES = "2026-11-26T06:00:00Z"
ADMIN_ID = "4d5e6f70-8888-4999-8aaa-111122223333"
ADMIN_TOKEN = "example-admin-token"
OFFICER_ID = "1a2b3c4d-5555-4666-8777-888899990000"
OFFICER_TOKEN = "example-officer-token"


def _person(user_id: str, token: str, user_type: str, *, disabled_at: str | None = None) -> dict[str, Any]:
    return {
        "id": user_id,
        "name": "Operations Admin" if user_type == "admin" else "Maine Orthopedics",
        "email": "admin@example.com" if user_type == "admin" else "office-maine@example.com",
        "user_type": user_type,
        "practice_name": None if user_type == "admin" else "Maine Orthopedics",
        "timezone": None if user_type == "admin" else "America/New_York",
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "token_expires_at": EXPIRES,
        "session_revoked_at": None,
        "disabled_at": disabled_at,
    }


def _matches(row: dict[str, Any], filters: list[dict[str, Any]]) -> bool:
    for item in filters:
        value = row.get(item["column"])
        if item["op"] == "eq" and value != item["value"]:
            return False
        if item["op"] == "neq" and value == item["value"]:
            return False
    return True


class _Accounts:
    def __init__(self, users: list[dict[str, Any]], patients: dict[str, list[str]] | None = None) -> None:
        self.users = users
        self.patients = {} if patients is None else patients
        self.coverage: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.error: GaiaError | None = None
        self.write_error: GaiaError | None = None
        self.insert_error: GaiaError | None = None
        self.transaction_error: GaiaError | None = None

    def select(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        column = body["filters"][0]
        if self.error is not None and column["column"] == "token_hash":
            raise self.error
        if body["table"] == "patients":
            if column["value"] not in self.patients:
                return {"rows": []}
            return {"rows": [{"patient_ids": self.patients[column["value"]]}]}
        if body["table"] == "patient_health_coverage":
            rows = [row for row in self.coverage.values() if _matches(row, body["filters"])]
            return {"rows": rows[: body.get("limit", len(rows))]}
        if column["column"] == "token_hash":
            matched = [user for user in self.users if user.get("token_hash") == column["value"]]
        elif column["column"] == "id":
            matched = [user for user in self.users if user.get("id") == column["value"]]
        else:
            matched = []
        return {"rows": matched[:1]}

    def insert(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        if self.insert_error is not None:
            error = self.insert_error
            self.insert_error = None
            raise error
        if self.write_error is not None:
            raise self.write_error
        row = dict(body["rows"][0])
        if body["table"] == "patient_health_coverage":
            self._plans = getattr(self, "_plans", 0) + 1
            row.setdefault("coverage_id", f"a11ce000-1111-4222-8333-44445555660{self._plans}")
            self.coverage[row["coverage_id"]] = row
        else:
            row.setdefault("id", USER_ID)
        return {"rows": [row]}

    def update(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        if self.write_error is not None:
            raise self.write_error
        if self.error is not None:
            raise self.error
        if body.get("table") == "patient_health_coverage":
            for row in self.coverage.values():
                if _matches(row, body["filters"]):
                    row.update(body["set"])
        return {"count": 1}

    def delete(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        if self.error is not None:
            raise self.error
        if body.get("table") == "patient_health_coverage":
            gone = [key for key, row in self.coverage.items() if _matches(row, body["filters"])]
            for key in gone:
                del self.coverage[key]
        return {"count": 1}

    def transaction(self, operations: list[dict[str, Any]]) -> dict[str, Any]:
        self.calls.append({"operations": operations})
        if self.transaction_error is not None:
            raise self.transaction_error
        results: list[dict[str, Any]] = []
        for operation in operations:
            body = {key: value for key, value in operation.items() if key != "op"}
            if operation.get("op") == "insert" and body.get("table") == "patient_health_coverage":
                row = dict(body["rows"][0])
                self._plans = getattr(self, "_plans", 0) + 1
                row.setdefault("coverage_id", f"a11ce000-1111-4222-8333-44445555660{self._plans}")
                self.coverage[row["coverage_id"]] = row
                results.append({"rows": [row]})
            elif operation.get("op") == "update" and body.get("table") == "patient_health_coverage":
                for row in self.coverage.values():
                    if _matches(row, body["filters"]):
                        row.update(body["set"])
                results.append({"count": 1})
            else:
                results.append({"count": 1})
        return {"results": results}


class AccountStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Accounts) -> App:
        return App(gaia, clock=lambda: NOW)

    def test_disable_revokes_the_session_and_enable_clears_only_disabled_at(self) -> None:
        target = {"id": USER_ID, "disabled_at": None}
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), target])
        status, body = _call(
            self._app(gaia),
            "POST",
            f"/v1/accounts/{USER_ID.upper()}/disable",
            token=ADMIN_TOKEN,
        )
        self.assertEqual((status, body), (204, None))
        self.assertEqual(
            gaia.calls[2],
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": USER_ID}],
                "set": {"disabled_at": "2026-11-25T18:00:00Z", "session_revoked_at": "2026-11-25T18:00:00Z"},
                "require_count": 1,
            },
        )
        self.assertEqual(self.handler.messages, [f"POST /v1/accounts/{USER_ID.upper()}/disable 204"])
        self.assertNotIn(ADMIN_TOKEN, self.handler.messages[0])
        self.assertNotIn(ADMIN_TOKEN, json.dumps(gaia.calls))

        target["disabled_at"] = "2026-11-25T18:00:00Z"
        again, again_body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}/disable", token=ADMIN_TOKEN)
        self.assertEqual((again, again_body), (204, None))
        self.assertEqual(len(gaia.calls), 5)

        enabled, enabled_body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}/enable", token=ADMIN_TOKEN)
        self.assertEqual((enabled, enabled_body), (204, None))
        self.assertEqual(gaia.calls[-1]["set"], {"disabled_at": None})
        self.assertNotIn("session_revoked_at", gaia.calls[-1]["set"])

    def test_an_enabled_account_is_not_written_again(self) -> None:
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), {"id": USER_ID, "disabled_at": None}])
        status, body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}/enable", token=ADMIN_TOKEN)
        self.assertEqual((status, body), (204, None))
        self.assertEqual([call["filters"][0]["column"] for call in gaia.calls], ["token_hash", "id"])

    def test_a_caller_who_is_not_an_admin_does_not_read_the_account(self) -> None:
        gaia = _Accounts(
            [
                _person(OFFICER_ID, OFFICER_TOKEN, "officer"),
                _person(ADMIN_ID, ADMIN_TOKEN, "admin"),
                {"id": USER_ID, "disabled_at": None},
            ]
        )
        status, body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}/disable", token=OFFICER_TOKEN)
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "permission_denied")
        self.assertEqual(body["error"]["message"], "Only an admin may disable an account.")
        self.assertEqual([call["filters"][0]["column"] for call in gaia.calls], ["token_hash"])

        missing, missing_body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}/enable")
        self.assertEqual(missing, 401)
        self.assertEqual(missing_body["error"]["code"], "session_invalid")

        unknown, unknown_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts/aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee/disable",
            token=ADMIN_TOKEN,
        )
        self.assertEqual(unknown, 404)
        self.assertEqual(unknown_body["error"]["code"], "unknown_user")

        shape, shape_body = _call(self._app(gaia), "POST", "/v1/accounts/not-a-uuid/disable", token=ADMIN_TOKEN)
        self.assertEqual(shape, 404)
        self.assertEqual(shape_body["error"]["code"], "not_found")

        posted, posted_body = _call(self._app(gaia), "GET", f"/v1/accounts/{USER_ID}/disable", token=ADMIN_TOKEN)
        self.assertEqual(posted, 405)
        self.assertEqual(posted_body["error"]["code"], "method_not_allowed")

    def test_a_disabled_admin_cannot_enable_an_account(self) -> None:
        admin = _person(ADMIN_ID, ADMIN_TOKEN, "admin", disabled_at="2026-11-25T17:00:00Z")
        gaia = _Accounts([admin, {"id": USER_ID, "disabled_at": "2026-11-25T17:00:00Z"}])
        status, body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}/enable", token=ADMIN_TOKEN)
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "account_disabled")
        self.assertEqual([call["filters"][0]["column"] for call in gaia.calls], ["token_hash"])

    def test_a_gaia_failure_hides_the_token(self) -> None:
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin")])
        gaia.error = GaiaError(0, "unavailable", "Gaia is not reachable.")
        status, body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}/disable", token=ADMIN_TOKEN)
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn(ADMIN_TOKEN, json.dumps(body))


class DeleteAccountTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Accounts) -> App:
        return App(gaia, clock=lambda: NOW)

    def test_delete_removes_an_empty_patient_list_with_the_account(self) -> None:
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), {"id": USER_ID}], {USER_ID: []})
        status, body = _call(self._app(gaia), "DELETE", f"/v1/accounts/{USER_ID.upper()}/", token=ADMIN_TOKEN)
        self.assertEqual(status, 404)

        status, body = _call(self._app(gaia), "DELETE", f"/v1/accounts/{USER_ID.upper()}", token=ADMIN_TOKEN)
        self.assertEqual((status, body), (204, None))
        self.assertEqual(
            gaia.calls[-1],
            {
                "operations": [
                    {
                        "op": "delete",
                        "table": "patient_health_coverage",
                        "filters": [{"column": "patient_id", "op": "eq", "value": USER_ID}],
                    },
                    {
                        "op": "delete",
                        "table": "patients",
                        "filters": [{"column": "doctor_id", "op": "eq", "value": USER_ID}],
                        "require_count": 1,
                    },
                    {
                        "op": "delete",
                        "table": "users",
                        "filters": [{"column": "id", "op": "eq", "value": USER_ID}],
                        "require_count": 1,
                    },
                ]
            },
        )
        self.assertEqual(self.handler.messages[-1], f"DELETE /v1/accounts/{USER_ID.upper()} 204")
        self.assertNotIn(ADMIN_TOKEN, self.handler.messages[-1])

        alone = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin")])
        own, own_body = _call(self._app(alone), "DELETE", f"/v1/accounts/{ADMIN_ID}", token=ADMIN_TOKEN)
        self.assertEqual((own, own_body), (204, None))
        self.assertEqual(
            [step["table"] for step in alone.calls[-1]["operations"]],
            ["patient_health_coverage", "users"],
        )

    def test_a_non_empty_list_or_an_audit_reference_deletes_nothing(self) -> None:
        patient = "6b9f1c2a-1111-4222-8333-444455556666"
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), {"id": USER_ID}], {USER_ID: [patient]})
        status, body = _call(self._app(gaia), "DELETE", f"/v1/accounts/{USER_ID}", token=ADMIN_TOKEN)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "account_in_use")
        self.assertEqual(
            body["error"]["message"],
            "This account is referenced by an active or decided request as patient or requester, "
            "is assigned to a pending request, its patient list is not empty, "
            "or its id is on an officer or reviewer list.",
        )
        self.assertNotIn(patient, json.dumps(body))
        self.assertNotIn("operations", json.dumps(gaia.calls))

        referenced = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), {"id": USER_ID}])
        referenced.transaction_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "users_in_active_request",
        )
        blocked, blocked_body = _call(self._app(referenced), "DELETE", f"/v1/accounts/{USER_ID}", token=ADMIN_TOKEN)
        self.assertEqual(blocked, 409)
        self.assertEqual(blocked_body["error"]["code"], "account_in_use")
        self.assertNotIn("fkey", json.dumps(blocked_body))
        self.assertNotIn(ADMIN_TOKEN, json.dumps(blocked_body))

    def test_a_caller_who_is_not_an_admin_does_not_read_the_account(self) -> None:
        gaia = _Accounts(
            [
                _person(OFFICER_ID, OFFICER_TOKEN, "officer"),
                _person(ADMIN_ID, ADMIN_TOKEN, "admin"),
                {"id": USER_ID},
            ]
        )
        status, body = _call(self._app(gaia), "DELETE", f"/v1/accounts/{USER_ID}", token=OFFICER_TOKEN)
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "permission_denied")
        self.assertEqual(body["error"]["message"], "Only an admin may delete an account.")
        self.assertEqual([call["filters"][0]["column"] for call in gaia.calls], ["token_hash"])

        unknown, unknown_body = _call(
            self._app(gaia),
            "DELETE",
            "/v1/accounts/aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
            token=ADMIN_TOKEN,
        )
        self.assertEqual(unknown, 404)
        self.assertEqual(unknown_body["error"]["code"], "unknown_user")
        self.assertNotIn("patients", json.dumps(gaia.calls))

        shape, shape_body = _call(self._app(gaia), "DELETE", "/v1/accounts/not-a-uuid", token=ADMIN_TOKEN)
        self.assertEqual(shape, 404)
        self.assertEqual(shape_body["error"]["code"], "not_found")

        posted, posted_body = _call(self._app(gaia), "POST", f"/v1/accounts/{USER_ID}", token=ADMIN_TOKEN)
        self.assertEqual(posted, 405)
        self.assertEqual(posted_body["error"]["code"], "method_not_allowed")
        self.assertNotIn("reachable", json.dumps(body))

        listed = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), {"id": USER_ID}])
        listed.transaction_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "users_on_patient_list",
        )
        stayed, stayed_body = _call(self._app(listed), "DELETE", f"/v1/accounts/{USER_ID}", token=ADMIN_TOKEN)
        self.assertEqual(stayed, 409)
        self.assertEqual(stayed_body["error"]["code"], "account_in_use")
        self.assertEqual(listed.calls[-1]["operations"][0]["table"], "patient_health_coverage")
        self.assertNotIn("users_on_patient_list", json.dumps(stayed_body))


MEMBER_TOKEN = "example-member-token"
COVERAGE = {
    "health_plan_name": " Oxbridge PPO ",
    "health_plan_id": " OXB-1005 ",
    "coverage_start": "2026-01-01",
    "coverage_end": "2028-12-31",
}
COVERAGE_ID = "a11ce000-1111-4222-8333-444455556601"
STORED_COVERAGE = {
    "coverage_id": COVERAGE_ID,
    "patient_id": USER_ID,
    "health_plan_name": "Oxbridge PPO",
    "health_plan_id": "OXB-1005",
    "coverage_start": "2026-01-01",
    "coverage_end": "2028-12-31",
    "coverage_rules": None,
    "is_primary": True,
}


class AccountUpdateTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Accounts) -> App:
        return App(gaia, clock=lambda: NOW)

    def test_a_member_renames_itself_and_keeps_its_own_email(self) -> None:
        member = _person(USER_ID, MEMBER_TOKEN, "member")
        member["name"] = "Ada Lovelace"
        member["email"] = STORED
        gaia = _Accounts([member])
        status, body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID.upper()}",
            {"name": " Ada Byron ", "email": " ADA@example.com "},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, {"user_id": USER_ID, "name": "Ada Byron", "email": STORED})
        self.assertEqual(gaia.calls[-1]["set"], {"name": "Ada Byron"})
        self.assertNotIn("email", gaia.calls[-1]["set"])
        self.assertEqual(gaia.calls[0]["filters"][0]["column"], "token_hash")
        self.assertEqual(len(gaia.calls), 2)
        self.assertNotIn(MEMBER_TOKEN, self.handler.messages[-1])
        self.assertNotIn(STORED, self.handler.messages[-1])

    def test_an_admin_updates_another_account_and_a_stranger_does_not_read_it(self) -> None:
        member = {"id": USER_ID, "name": "Ada Lovelace", "email": STORED, "user_type": "member"}
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), _person(OFFICER_ID, OFFICER_TOKEN, "officer"), member])
        refused, refused_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}",
            {"email": "other@example.com"},
            token=OFFICER_TOKEN,
        )
        self.assertEqual(refused, 403)
        self.assertEqual(refused_body["error"]["code"], "permission_denied")
        self.assertEqual([call["filters"][0]["column"] for call in gaia.calls], ["token_hash"])

        status, body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}",
            {"email": "Other@Example.com"},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, {"user_id": USER_ID, "name": "Ada Lovelace", "email": "other@example.com"})
        self.assertEqual(gaia.calls[-1]["set"], {"email": "other@example.com"})

        gaia.write_error = GaiaError(409, "constraint_violation", "The statement violates a constraint.", "users_email_unique")
        taken, taken_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}",
            {"email": "admin@example.com"},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(taken, 409)
        self.assertEqual(taken_body["error"]["code"], "email_already_registered")
        self.assertNotIn("admin@example.com", json.dumps(taken_body))

    def test_a_signed_in_officer_cannot_create_an_account(self) -> None:
        gaia = _Accounts([_person(OFFICER_ID, OFFICER_TOKEN, "officer"), _person(ADMIN_ID, ADMIN_TOKEN, "admin")])
        status, body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {"name": "Ada Lovelace", "email": STORED},
            token=OFFICER_TOKEN,
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "permission_denied")
        self.assertEqual(body["error"]["message"], "Only an admin may create an account.")
        self.assertEqual([call.get("table") for call in gaia.calls], ["users"])
        self.assertEqual(gaia.calls[0]["filters"][0]["column"], "token_hash")
        self.assertNotIn(STORED, json.dumps(gaia.calls))

        created, created_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {"name": " Ada Lovelace ", "email": ADDRESS},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(created, 201)
        self.assertEqual(created_body["user_type"], "member")
        self.assertEqual(created_body["name"], "Ada Lovelace")
        self.assertEqual(gaia.calls[-1]["rows"][0]["user_type"], "member")
        self.assertNotIn(ADMIN_TOKEN, self.handler.messages[-1])

        reviewer, reviewer_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {"name": "Nurse Reviewer", "email": "nurse@example.com", "user_type": " reviewer "},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(reviewer, 201)
        self.assertEqual(reviewer_body["user_type"], "reviewer")
        self.assertEqual(gaia.calls[-1]["rows"][0]["practice_name"], None)
        self.assertEqual(gaia.calls[-1]["rows"][0]["timezone"], None)

        blank, blank_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {"name": "Nurse Reviewer", "email": "nurse@example.com", "user_type": "  "},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(blank, 400)
        self.assertEqual(blank_body["error"]["code"], "invalid_user_type")
        inserts = [call for call in gaia.calls if "rows" in call]
        self.assertEqual(inserts[-1]["rows"][0]["user_type"], "reviewer")

        officer, officer_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {"name": "Maine", "email": "maine@example.com", "user_type": "officer"},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(officer, 400)
        self.assertEqual(officer_body["error"]["code"], "invalid_practice")

        timezone, timezone_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {
                "name": "Maine",
                "email": "maine@example.com",
                "user_type": "officer",
                "practice_name": "Maine Orthopedics",
            },
            token=ADMIN_TOKEN,
        )
        self.assertEqual(timezone, 400)
        self.assertEqual(timezone_body["error"]["code"], "invalid_timezone")

    def test_an_admin_creates_an_officer_and_a_bad_type_is_refused(self) -> None:
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin")])
        created, created_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {
                "name": " Vermont Clinic ",
                "email": "vermont@example.com",
                "user_type": "officer",
                "practice_name": " Vermont Clinic ",
                "timezone": " America/New_York ",
            },
            token=ADMIN_TOKEN,
        )
        self.assertEqual(created, 201)
        self.assertEqual(created_body["user_type"], "officer")
        self.assertEqual(gaia.calls[-1]["rows"][0]["name"], "Vermont Clinic")
        self.assertEqual(gaia.calls[-1]["rows"][0]["practice_name"], "Vermont Clinic")
        self.assertEqual(gaia.calls[-1]["rows"][0]["timezone"], "America/New_York")

        gaia.write_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "users_user_type_fkey",
        )
        unknown, unknown_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {"name": "Auditor", "email": "auditor@example.com", "user_type": "auditor"},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(unknown, 400)
        self.assertEqual(unknown_body["error"]["code"], "invalid_user_type")
        self.assertNotIn("auditor", json.dumps(unknown_body))
        self.assertNotIn("users_user_type_fkey", json.dumps(unknown_body))

        gaia.write_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "users_timezone_iana",
        )
        zone, zone_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {
                "name": "Vermont Clinic",
                "email": "vermont@example.com",
                "user_type": "officer",
                "practice_name": "Vermont Clinic",
                "timezone": "Not/AZone",
            },
            token=ADMIN_TOKEN,
        )
        self.assertEqual(zone, 400)
        self.assertEqual(zone_body["error"]["code"], "invalid_timezone")
        self.assertNotIn("Not/AZone", json.dumps(zone_body))

        gaia.write_error = None
        inserts = [call for call in gaia.calls if "rows" in call]
        extra, extra_body = _call(
            self._app(gaia),
            "POST",
            "/v1/accounts",
            {"name": "Ada Lovelace", "email": STORED, "user_type": "member", "practice_name": "Some Practice"},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(extra, 400)
        self.assertEqual(extra_body["error"]["code"], "invalid_account")
        self.assertEqual([call for call in gaia.calls if "rows" in call], inserts)

    def test_an_empty_update_writes_nothing_and_an_unknown_account_is_not_found(self) -> None:
        member = _person(USER_ID, MEMBER_TOKEN, "member")
        member["name"] = "Ada Lovelace"
        member["email"] = STORED
        gaia = _Accounts([member, _person(ADMIN_ID, ADMIN_TOKEN, "admin")])
        status, body = _call(self._app(gaia), "PATCH", f"/v1/accounts/{USER_ID}", {}, token=MEMBER_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(body, {"user_id": USER_ID, "name": "Ada Lovelace", "email": STORED})
        self.assertEqual([call["filters"][0]["column"] for call in gaia.calls], ["token_hash"])

        missing = "9e2a4f5d-4444-4555-8666-777788889999"
        unknown, unknown_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{missing}",
            {"name": "Dana Ortiz"},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(unknown, 404)
        self.assertEqual(unknown_body["error"]["code"], "unknown_user")
        self.assertNotIn("set", gaia.calls[-1])


class CoverageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("apollo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def _app(self, gaia: _Accounts) -> App:
        return App(gaia, clock=lambda: NOW)

    def _member(self) -> dict[str, Any]:
        member = _person(USER_ID, MEMBER_TOKEN, "member")
        member["name"] = "Ada Lovelace"
        member["email"] = STORED
        return member

    def test_a_member_records_and_replaces_one_plan_without_removing_the_account(self) -> None:
        gaia = _Accounts([self._member(), _person(OFFICER_ID, OFFICER_TOKEN, "officer")])
        status, body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID.upper()}/coverage",
            COVERAGE,
            token=MEMBER_TOKEN,
        )
        self.assertEqual(status, 201)
        self.assertEqual(body, STORED_COVERAGE)
        self.assertEqual(gaia.calls[-1]["rows"][0]["health_plan_id"], "OXB-1005")
        self.assertEqual(gaia.calls[-1]["rows"][0]["is_primary"], True)
        self.assertNotIn("OXB-1005", self.handler.messages[-1])

        again, again_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "coverage_end": "2027-12-31", "is_primary": False},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(again, 200)
        self.assertEqual(again_body["coverage_id"], COVERAGE_ID)
        self.assertEqual(again_body["coverage_end"], "2027-12-31")
        self.assertEqual(again_body["is_primary"], True)
        self.assertEqual(gaia.calls[-1]["set"]["coverage_end"], "2027-12-31")
        self.assertNotIn("patient_id", gaia.calls[-1]["set"])

        second, second_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "health_plan_id": " OXB-2002 ", "coverage_rules": " Referral required "},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(second, 201)
        self.assertEqual(second_body["health_plan_id"], "OXB-2002")
        self.assertEqual(second_body["is_primary"], False)
        self.assertEqual(second_body["coverage_rules"], "Referral required")
        self.assertEqual(gaia.coverage[COVERAGE_ID]["health_plan_id"], "OXB-1005")
        self.assertEqual(len(gaia.coverage), 2)

        removed, removed_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{USER_ID}/coverage/{second_body['coverage_id']}",
            token=MEMBER_TOKEN,
        )
        self.assertEqual((removed, removed_body), (204, None))
        self.assertEqual(gaia.calls[-1]["filters"][0]["column"], "coverage_id")
        self.assertIn(COVERAGE_ID, gaia.coverage)
        self.assertEqual(len(gaia.coverage), 1)

    def test_bad_coverage_and_other_callers_are_refused(self) -> None:
        gaia = _Accounts(
            [
                self._member(),
                _person(OFFICER_ID, OFFICER_TOKEN, "officer"),
                _person(ADMIN_ID, ADMIN_TOKEN, "admin"),
            ]
        )
        missing_end, missing_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {"health_plan_name": "Oxbridge PPO", "health_plan_id": "OXB-1005", "coverage_start": "2026-01-01"},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(missing_end, 400)
        self.assertEqual(missing_body["error"]["code"], "invalid_coverage")
        self.assertEqual([call["filters"][0]["column"] for call in gaia.calls], ["token_hash"])

        officer, officer_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{OFFICER_ID}/coverage",
            COVERAGE,
            token=OFFICER_TOKEN,
        )
        self.assertEqual(officer, 403)
        self.assertEqual(officer_body["error"]["code"], "permission_denied")

        stranger, stranger_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            COVERAGE,
            token=OFFICER_TOKEN,
        )
        self.assertEqual(stranger, 403)
        self.assertEqual([call["table"] for call in gaia.calls if call.get("table") == "patient_health_coverage"], [])

        admin_self, admin_self_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{ADMIN_ID}/coverage",
            COVERAGE,
            token=ADMIN_TOKEN,
        )
        self.assertEqual(admin_self, 403)

        typed, typed_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{OFFICER_ID}/coverage",
            COVERAGE,
            token=ADMIN_TOKEN,
        )
        self.assertEqual(typed, 409)
        self.assertEqual(typed_body["error"]["code"], "coverage_member")
        self.assertNotIn("officer", json.dumps(typed_body))

        absent, absent_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            token=MEMBER_TOKEN,
        )
        self.assertEqual(absent, 404)
        self.assertEqual(absent_body["error"]["code"], "coverage_not_found")

        gaia.write_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "patient_health_coverage_plan_id_unique",
        )
        taken, taken_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            COVERAGE,
            token=MEMBER_TOKEN,
        )
        self.assertEqual(taken, 409)
        self.assertEqual(taken_body["error"]["code"], "plan_id_already_registered")
        self.assertNotIn("OXB-1005", json.dumps(taken_body))

        gaia.write_error = None
        gaia.coverage[COVERAGE_ID] = dict(STORED_COVERAGE)
        gaia.write_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "patient_health_coverage_plan_id_unique",
        )
        replaced, replaced_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            {"health_plan_id": "OXB-TAKEN"},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(replaced, 409)
        self.assertEqual(replaced_body["error"]["code"], "plan_id_already_registered")
        self.assertEqual(gaia.calls[-1]["set"]["health_plan_id"], "OXB-TAKEN")
        self.assertNotIn("OXB-TAKEN", json.dumps(replaced_body))

    def test_coverage_shape_and_a_lost_insert_are_refused_or_replaced(self) -> None:
        gaia = _Accounts([self._member(), _person(OFFICER_ID, OFFICER_TOKEN, "officer"), _person(ADMIN_ID, ADMIN_TOKEN, "admin")])
        blank, blank_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "health_plan_name": "  "},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(blank, 400)
        self.assertEqual(blank_body["error"]["code"], "invalid_coverage")

        impossible, impossible_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "coverage_end": "2026-02-31"},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(impossible, 400)
        self.assertEqual(impossible_body["error"]["code"], "invalid_coverage")

        listed, listed_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "coverage_list": [{"health_plan_name": "Other"}]},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(listed, 400)
        self.assertEqual(listed_body["error"]["code"], "invalid_coverage")
        self.assertEqual([call["table"] for call in gaia.calls if call.get("table") == "patient_health_coverage"], [])

        gaia.insert_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "patient_health_coverage_plan_id_unique",
        )
        raced, raced_body = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            COVERAGE,
            token=MEMBER_TOKEN,
        )
        self.assertEqual(raced, 409)
        self.assertEqual(raced_body["error"]["code"], "plan_id_already_registered")
        self.assertIn("rows", gaia.calls[-1])
        self.assertNotIn("patient_health_coverage_plan_id_unique", json.dumps(raced_body))

        own, own_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{OFFICER_ID}/coverage/{COVERAGE_ID}",
            token=OFFICER_TOKEN,
        )
        self.assertEqual(own, 403)
        self.assertEqual(own_body["error"]["code"], "permission_denied")

        stranger, stranger_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            token=OFFICER_TOKEN,
        )
        self.assertEqual(stranger, 403)
        self.assertEqual(stranger_body["error"]["code"], "permission_denied")
        self.assertNotIn("patient_health_coverage", [call.get("table") for call in gaia.calls[-2:]])

        admin, admin_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{OFFICER_ID}/coverage/{COVERAGE_ID}",
            token=ADMIN_TOKEN,
        )
        self.assertEqual(admin, 404)
        self.assertEqual(admin_body["error"]["code"], "coverage_not_found")

    def test_one_plan_stays_primary_and_update_changes_only_the_given_fields(self) -> None:
        gaia = _Accounts([self._member(), _person(ADMIN_ID, ADMIN_TOKEN, "admin")])
        _status, first = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "is_primary": False},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(first["is_primary"], True)

        _second_status, second = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "health_plan_id": "OXB-2002", "is_primary": True},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(second["is_primary"], True)
        self.assertEqual(gaia.coverage[COVERAGE_ID]["is_primary"], False)
        self.assertEqual(gaia.calls[-1]["operations"][0]["set"], {"is_primary": False})
        self.assertEqual(gaia.calls[-1]["operations"][1]["op"], "insert")

        switched, switched_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            {"is_primary": True},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(switched, 200)
        self.assertEqual(switched_body["is_primary"], True)
        self.assertEqual(switched_body["health_plan_id"], "OXB-1005")
        self.assertEqual(gaia.coverage[second["coverage_id"]]["is_primary"], False)
        self.assertEqual(gaia.calls[-1]["operations"][1]["set"], {"is_primary": True})

        untouched = [call for call in gaia.calls if "set" in call]
        empty, empty_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            {},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(empty, 200)
        self.assertEqual(empty_body["coverage_rules"], None)
        self.assertEqual([call for call in gaia.calls if "set" in call], untouched)

        refused, refused_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            {"is_primary": False},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(refused, 409)
        self.assertEqual(refused_body["error"]["code"], "primary_coverage")
        self.assertEqual(gaia.coverage[COVERAGE_ID]["is_primary"], True)

        blocked, blocked_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            token=MEMBER_TOKEN,
        )
        self.assertEqual(blocked, 409)
        self.assertEqual(blocked_body["error"]["code"], "primary_coverage")
        self.assertIn(COVERAGE_ID, gaia.coverage)

        moved, _moved_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}/coverage/{second['coverage_id']}",
            {"is_primary": True},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(moved, 200)
        gone, gone_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{USER_ID}/coverage/{COVERAGE_ID}",
            token=MEMBER_TOKEN,
        )
        self.assertEqual((gone, gone_body), (204, None))
        self.assertNotIn(COVERAGE_ID, gaia.coverage)
        self.assertEqual(gaia.coverage[second["coverage_id"]]["is_primary"], True)

        missing = "9e2a4f5d-4444-4555-8666-777788889999"
        unknown, unknown_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{missing}/coverage/{COVERAGE_ID}",
            {"health_plan_name": "Other"},
            token=ADMIN_TOKEN,
        )
        self.assertEqual(unknown, 404)
        self.assertEqual(unknown_body["error"]["code"], "unknown_user")

        collection, collection_body = _call(
            self._app(gaia),
            "DELETE",
            f"/v1/accounts/{USER_ID}/coverage",
            token=MEMBER_TOKEN,
        )
        self.assertEqual(collection, 405)
        self.assertEqual(collection_body["error"]["code"], "method_not_allowed")

    def test_an_ended_plan_cannot_become_primary(self) -> None:
        gaia = _Accounts([self._member()])
        _status, current = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            COVERAGE,
            token=MEMBER_TOKEN,
        )
        _ended_status, ended = _call(
            self._app(gaia),
            "PUT",
            f"/v1/accounts/{USER_ID}/coverage",
            {**COVERAGE, "health_plan_id": "OXB-2002", "coverage_end": "2026-11-24"},
            token=MEMBER_TOKEN,
        )
        writes = [call for call in gaia.calls if "set" in call or "operations" in call]
        refused, refused_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}/coverage/{ended['coverage_id']}",
            {"is_primary": True},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(refused, 409)
        self.assertEqual(refused_body["error"]["code"], "coverage_ended")
        self.assertNotIn("2026-11-24", json.dumps(refused_body))
        self.assertEqual(gaia.coverage[current["coverage_id"]]["is_primary"], True)
        self.assertEqual(gaia.coverage[ended["coverage_id"]]["is_primary"], False)
        self.assertEqual([call for call in gaia.calls if "set" in call or "operations" in call], writes)

        extended, extended_body = _call(
            self._app(gaia),
            "PATCH",
            f"/v1/accounts/{USER_ID}/coverage/{ended['coverage_id']}",
            {"is_primary": True, "coverage_end": "2026-11-25"},
            token=MEMBER_TOKEN,
        )
        self.assertEqual(extended, 200)
        self.assertEqual(extended_body["is_primary"], True)
        self.assertEqual(extended_body["coverage_end"], "2026-11-25")
        self.assertEqual(gaia.coverage[current["coverage_id"]]["is_primary"], False)
