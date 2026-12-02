"""CreateAccount trims the email and inserts a user with no type and no links."""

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
        "patient_id": None,
        "practice_name": None if user_type == "admin" else "Maine Orthopedics",
        "timezone": None if user_type == "admin" else "America/New_York",
        "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
        "token_expires_at": EXPIRES,
        "session_revoked_at": None,
        "disabled_at": disabled_at,
    }


class _Accounts:
    def __init__(self, users: list[dict[str, Any]], patients: dict[str, list[str]] | None = None) -> None:
        self.users = users
        self.patients = {} if patients is None else patients
        self.calls: list[dict[str, Any]] = []
        self.error: GaiaError | None = None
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
        if column["column"] == "token_hash":
            matched = [user for user in self.users if user.get("token_hash") == column["value"]]
        elif column["column"] == "id":
            matched = [user for user in self.users if user.get("id") == column["value"]]
        else:
            matched = []
        return {"rows": matched[:1]}

    def update(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        if self.error is not None:
            raise self.error
        return {"count": 1}

    def transaction(self, operations: list[dict[str, Any]]) -> dict[str, Any]:
        self.calls.append({"operations": operations})
        if self.transaction_error is not None:
            raise self.transaction_error
        return {"results": [{"count": 1} for _operation in operations]}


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
        self.assertEqual([step["table"] for step in alone.calls[-1]["operations"]], ["users"])

    def test_a_non_empty_list_or_an_audit_reference_deletes_nothing(self) -> None:
        patient = "6b9f1c2a-1111-4222-8333-444455556666"
        gaia = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), {"id": USER_ID}], {USER_ID: [patient]})
        status, body = _call(self._app(gaia), "DELETE", f"/v1/accounts/{USER_ID}", token=ADMIN_TOKEN)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "account_in_use")
        self.assertEqual(body["error"]["message"], "This account is named by a request or a workflow row, or its patient list is not empty.")
        self.assertNotIn(patient, json.dumps(body))
        self.assertNotIn("operations", json.dumps(gaia.calls))

        referenced = _Accounts([_person(ADMIN_ID, ADMIN_TOKEN, "admin"), {"id": USER_ID}])
        referenced.transaction_error = GaiaError(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            "requests_requester_id_fkey",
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
