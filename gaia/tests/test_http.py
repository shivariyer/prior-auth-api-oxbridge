"""The HTTP service: health, credentials, and the four storage routes."""

from __future__ import annotations

import io
import json
import logging
import threading
import unittest
import urllib.error
import urllib.request
from typing import Any

from gaia.auth import APOLLO_TOKEN_ENV, MILO_TOKEN_ENV, ServiceCredentials
from gaia.http import DATABASE_URL_ENV, PORT_ENV, App, bind, settings_from_environ

APOLLO_TOKEN = "apollo-service-token"
MILO_TOKEN = "milo-service-token"
NOTE = "Low back pain, conservative care completed."


class _Column:
    def __init__(self, name: str) -> None:
        self.name = name


class _Cursor:
    def __init__(self, columns: list[str], rows: list[tuple[Any, ...]], count: int) -> None:
        self.description = [_Column(name) for name in columns]
        self.rows = rows
        self._rows = rows
        self.count = count
        self.rowcount = count

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def execute(self, sql: str, _params: object = None) -> None:
        if sql.startswith("UPDATE") or sql.startswith("DELETE"):
            self.rowcount = self.count
            self._rows = []
            return
        self.rowcount = len(self.rows)
        self._rows = self.rows

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self._rows


class _Transaction:
    def __enter__(self) -> _Transaction:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


class _Connection:
    def __init__(self, cursor: _Cursor) -> None:
        self.cursor_obj = cursor
        self.closed = False

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *_args: object) -> bool:
        self.closed = True
        return False

    def transaction(self) -> _Transaction:
        return _Transaction()

    def cursor(self) -> _Cursor:
        return self.cursor_obj

    def rollback(self) -> None:
        return None


class _Connect:
    def __init__(self, columns: list[str] | None = None, rows: list[tuple[Any, ...]] | None = None, count: int = 1) -> None:
        self.opens = 0
        self.connection = _Connection(_Cursor(columns or [], rows or [], count))

    def __call__(self) -> _Connection:
        self.opens += 1
        return self.connection


def _credentials() -> ServiceCredentials:
    return ServiceCredentials(apollo=APOLLO_TOKEN, milo=MILO_TOKEN)


def _call(
    app: App,
    method: str,
    path: str,
    body: object = None,
    *,
    token: str | None = None,
    service: str | None = None,
    content_length: str | None = None,
) -> tuple[int, object]:
    raw = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "SCRIPT_NAME": "",
        "QUERY_STRING": "",
        "SERVER_NAME": "gaia",
        "SERVER_PORT": "8080",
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
    if service is not None:
        environ["HTTP_X_ACTOR_SERVICE"] = service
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


class HttpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.messages = self.handler.messages
        self.log = logging.getLogger("gaia.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)
        self.connect = _Connect(columns=["id", "approval_status"], rows=[("req-1", "pending")])
        self.app = App(_credentials(), self.connect)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def test_healthz_does_not_open_the_database(self) -> None:
        status, body = _call(self.app, "GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True})
        self.assertEqual(self.connect.opens, 0)
        self.assertEqual(self.messages, ["GET /healthz 200"])

    def test_a_missing_or_mismatched_token_is_rejected_before_the_database(self) -> None:
        status, body = _call(
            self.app,
            "POST",
            "/v1/rows/select",
            {"table": "requests", "columns": ["id"], "limit": 1},
            token=MILO_TOKEN,
            service="apollo",
        )
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "service_credential_rejected")
        self.assertNotIn(MILO_TOKEN, json.dumps(body))
        self.assertEqual(self.connect.opens, 0)
        self.assertEqual(self.messages, ["POST /v1/rows/select 401 service_credential_rejected"])
        self.assertNotIn(MILO_TOKEN, self.messages[0])

    def test_select_insert_update_and_transaction_return_their_results(self) -> None:
        status, body = _call(
            self.app,
            "POST",
            "/v1/rows/select",
            {"table": "requests", "columns": ["id", "approval_status"], "limit": 1},
            token=MILO_TOKEN,
            service="milo",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, {"rows": [{"id": "req-1", "approval_status": "pending"}]})
        self.assertTrue(self.connect.connection.closed)

        inserted, insert_body = _call(
            self.app,
            "POST",
            "/v1/rows/insert",
            {"table": "requests", "rows": [{"id": "req-1", "requester_notes": NOTE}]},
            token=MILO_TOKEN,
            service="milo",
        )
        self.assertEqual(inserted, 200)
        self.assertEqual(insert_body["rows"][0]["id"], "req-1")
        self.assertNotIn(NOTE, "\n".join(self.messages))
        self.assertNotIn(MILO_TOKEN, "\n".join(self.messages))

        updated, update_body = _call(
            self.app,
            "POST",
            "/v1/rows/update",
            {
                "table": "requests",
                "filters": [{"column": "id", "op": "eq", "value": "req-1"}],
                "set": {"diagnosis": "M54.5"},
            },
            token=MILO_TOKEN,
            service="milo",
        )
        self.assertEqual(updated, 200)
        self.assertEqual(update_body, {"count": 1})

        deleted, delete_body = _call(
            self.app,
            "POST",
            "/v1/rows/delete",
            {
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": "doc-1"}],
                "require_count": 1,
            },
            token=APOLLO_TOKEN,
            service="apollo",
        )
        self.assertEqual(deleted, 200)
        self.assertEqual(delete_body, {"count": 1})

        ran, results = _call(
            self.app,
            "POST",
            "/v1/transactions",
            {"operations": [{"op": "select", "table": "requests", "columns": ["id"], "limit": 1}]},
            token=MILO_TOKEN,
            service="milo",
        )
        self.assertEqual(ran, 200)
        self.assertEqual(results["results"][0]["rows"][0]["id"], "req-1")

    def test_a_hidden_column_and_a_bad_body_are_rejected(self) -> None:
        status, body = _call(
            self.app,
            "POST",
            "/v1/rows/select",
            {"table": "users", "columns": ["token_hash"], "limit": 1},
            token=MILO_TOKEN,
            service="milo",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["message"], "Unknown table or column.")
        self.assertNotIn("token_hash", json.dumps(body))

        malformed, malformed_body = _call(
            self.app,
            "POST",
            "/v1/rows/select",
            b"{not json",
            token=MILO_TOKEN,
            service="milo",
        )
        self.assertEqual(malformed, 400)
        self.assertEqual(malformed_body["error"]["message"], "The request body is not valid JSON.")
        self.assertEqual(self.connect.opens, 1)

        huge, huge_body = _call(
            self.app,
            "POST",
            "/v1/rows/select",
            b"{}",
            token=APOLLO_TOKEN,
            service="apollo",
            content_length=str(1_048_577),
        )
        self.assertEqual(huge, 400)
        self.assertIn("too large", huge_body["error"]["message"])

    def test_unknown_routes_do_not_open_the_database(self) -> None:
        missing, missing_body = _call(self.app, "GET", "/v1/rows/select")
        self.assertEqual(missing, 405)
        self.assertEqual(missing_body["error"]["code"], "method_not_allowed")
        absent, absent_body = _call(self.app, "POST", "/v1/admin", token=MILO_TOKEN, service="milo")
        self.assertEqual(absent, 404)
        self.assertEqual(absent_body["error"]["code"], "not_found")
        self.assertEqual(self.connect.opens, 0)

    def test_the_process_serves_health_and_a_select(self) -> None:
        server = bind(self.app, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.load(response), {"ok": True})

        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/rows/select",
            data=json.dumps({"table": "requests", "columns": ["id", "approval_status"], "limit": 1}).encode(),
            headers={"Authorization": f"Bearer {MILO_TOKEN}", "X-Actor-Service": "milo", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(json.load(response), {"rows": [{"id": "req-1", "approval_status": "pending"}]})

        denied = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/rows/select",
            data=b"{}",
            headers={"Authorization": f"Bearer {MILO_TOKEN}", "X-Actor-Service": "apollo"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(denied, timeout=5)
        self.assertEqual(caught.exception.code, 401)
        self.assertNotIn(MILO_TOKEN, caught.exception.read().decode())


class SettingsTest(unittest.TestCase):
    def test_settings_come_from_the_environment(self) -> None:
        settings = settings_from_environ(
            {
                DATABASE_URL_ENV: "postgresql://gaia@db/prior_auth",
                APOLLO_TOKEN_ENV: APOLLO_TOKEN,
                MILO_TOKEN_ENV: MILO_TOKEN,
            }
        )
        self.assertEqual(settings.database_url, "postgresql://gaia@db/prior_auth")
        self.assertEqual(settings.host, "0.0.0.0")
        self.assertEqual(settings.port, 8080)
        self.assertEqual(settings.credentials.apollo, APOLLO_TOKEN)

    def test_a_missing_url_or_a_bad_port_does_not_echo_secrets(self) -> None:
        with self.assertRaises(ValueError) as missing:
            settings_from_environ({APOLLO_TOKEN_ENV: APOLLO_TOKEN, MILO_TOKEN_ENV: MILO_TOKEN})
        self.assertIn(DATABASE_URL_ENV, str(missing.exception))
        self.assertNotIn(APOLLO_TOKEN, str(missing.exception))

        with self.assertRaises(ValueError) as bad_port:
            settings_from_environ(
                {
                    DATABASE_URL_ENV: "postgresql://gaia:super-secret@db/prior_auth",
                    APOLLO_TOKEN_ENV: APOLLO_TOKEN,
                    MILO_TOKEN_ENV: MILO_TOKEN,
                    PORT_ENV: "super-secret",
                }
            )
        self.assertNotIn("super-secret", str(bad_port.exception))


if __name__ == "__main__":
    unittest.main()
