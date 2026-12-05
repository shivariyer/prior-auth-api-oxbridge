"""The four storage routes against a throwaway Postgres loaded with the schema.

Milo cannot read token_hash. Apollo cannot insert a request. A shortened steps
array is a 409. A pickup with require_count 1 updates one row, and a second
pickup of the same unassigned row updates none. Apollo can insert and update
an account and a patient list. Milo can insert a request and update its notes.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import psycopg

from gaia.auth import ServiceCredentials
from gaia.http import App, bind
from gaia.tests.test_tx import (
    HAWAII,
    PATIENT,
    REVIEWER,
    SEED,
    _psql,
    _published_port,
    _record,
    _request,
    _snapshot,
    _wait_until_ready,
)

APOLLO_TOKEN = "apollo-service-token"
MILO_TOKEN = "milo-service-token"
_REQUEST = "9c0d1e2f-3333-4444-8555-666677778888"
_OTHER = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
_APOLLO = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa99"
_ADMIN = "4d5e6f70-8888-4999-8aaa-111122223333"
_VERMONT = "9a8b7c6d-1111-4222-8333-444455556666"
_NOTES = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa21"
_DEPARTED = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa31"
_WHEN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$"


class HttpPostgresTest(unittest.TestCase):
    container: str
    base: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.container = f"prior-auth-gaia-http-{os.getpid()}"
        cls.addClassCleanup(cls._stop)
        subprocess.run(["docker", "rm", "-f", cls.container], capture_output=True, check=False)
        subprocess.run(
            [
                "docker", "run", "-d", "--name", cls.container,
                "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                "-e", "POSTGRES_DB=prior_auth",
                "-p", "127.0.0.1::5432",
                "postgres:16-alpine",
            ],
            check=True,
            capture_output=True,
        )
        _wait_until_ready(cls.container)
        schema = (Path(__file__).resolve().parents[2] / "db" / "migrations" / "001_schema.sql").read_text()
        _psql(cls.container, schema)
        _psql(cls.container, "CREATE ROLE gaia LOGIN NOINHERIT; GRANT apollo_svc TO gaia; GRANT milo_svc TO gaia;")
        _psql(cls.container, SEED)
        port = _published_port(cls.container)
        credentials = ServiceCredentials(apollo=APOLLO_TOKEN, milo=MILO_TOKEN)

        def connect() -> psycopg.Connection:
            return psycopg.connect(host="127.0.0.1", port=port, user="gaia", dbname="prior_auth")

        cls.server = bind(App(credentials, connect), "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def _stop(cls) -> None:
        server = getattr(cls, "server", None)
        if server is not None:
            server.shutdown()
            server.server_close()
        thread = getattr(cls, "thread", None)
        if thread is not None:
            thread.join(5)
        if getattr(cls, "container", None):
            subprocess.run(["docker", "rm", "-f", cls.container], capture_output=True, check=False)

    def test_milo_cannot_read_token_hash(self) -> None:
        status, body = self._post(
            "/v1/rows/select",
            {"table": "users", "columns": ["token_hash"], "limit": 1},
            service="milo",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "gaia_rejected")
        self.assertEqual(body["error"]["message"], "Unknown table or column.")
        self.assertNotIn("token_hash", json.dumps(body))

        found, rows = self._post(
            "/v1/rows/select",
            {
                "table": "users",
                "columns": ["email"],
                "filters": [{"column": "email", "op": "eq", "value": "Office-Maine@Example.com"}],
                "limit": 5,
            },
            service="milo",
        )
        self.assertEqual(found, 200)
        self.assertEqual(rows, {"rows": [{"email": "office-maine@example.com"}]})

    def test_apollo_cannot_insert_a_request(self) -> None:
        status, body = self._post(
            "/v1/rows/insert",
            {"table": "requests", "rows": [_request(_APOLLO, "idem-apollo")]},
            service="apollo",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "gaia_rejected")
        self.assertEqual(body["error"]["message"], "Unknown table or column.")
        self.assertNotIn("requests", json.dumps(body))

        found, rows = self._post(
            "/v1/rows/select",
            {
                "table": "requests",
                "columns": ["id"],
                "filters": [{"column": "id", "op": "eq", "value": _APOLLO}],
                "limit": 5,
            },
            service="milo",
        )
        self.assertEqual(found, 200)
        self.assertEqual(rows, {"rows": []})

    def test_updating_append_only_workflow_returns_400(self) -> None:
        submitted, _body = self._submit(_OTHER, "idem-11")
        self.assertEqual(submitted, 200)

        status, body = self._post(
            "/v1/rows/update",
            {
                "table": "request_workflows",
                "filters": [{"column": "request_id", "op": "eq", "value": _OTHER}],
                "set": {"editor_notes": "SECRET-NOTE"},
                "require_count": 1,
            },
            service="milo",
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "gaia_rejected")
        self.assertNotIn("SECRET-NOTE", json.dumps(body))

        _status, stored = self._post(
            "/v1/rows/select",
            {
                "table": "request_workflows",
                "columns": ["action", "editor_notes"],
                "filters": [{"column": "request_id", "op": "eq", "value": _OTHER}],
                "limit": 1,
            },
            service="milo",
        )
        self.assertEqual(stored["rows"], [{"action": "submitted", "editor_notes": None}])

    def test_a_pickup_with_require_count_updates_one_row_or_none(self) -> None:
        submitted, _body = self._submit(_REQUEST, "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d")
        self.assertEqual(submitted, 200)
        status, body = self._post("/v1/transactions", _pickup(), service="milo")
        self.assertEqual(status, 200)
        self.assertEqual(body["results"][0], {"count": 1})

        lost, lost_body = self._post(
            "/v1/rows/update",
            {
                "table": "requests",
                "filters": [
                    {"column": "id", "op": "eq", "value": _REQUEST},
                    {"column": "assigned_to", "op": "is_null"},
                ],
                "set": {"assigned_to": REVIEWER, "assigned_at": "2026-11-25T18:20:00Z", "version": 3},
                "require_count": 1,
            },
            service="milo",
        )
        self.assertEqual(lost, 409)
        self.assertEqual(lost_body["error"]["code"], "row_count_mismatch")
        self.assertNotIn("1", json.dumps(lost_body))

        _status, stored = self._post(
            "/v1/rows/select",
            {
                "table": "requests",
                "columns": ["assigned_to"],
                "filters": [{"column": "id", "op": "eq", "value": _REQUEST}],
                "limit": 1,
            },
            service="milo",
        )
        self.assertEqual(stored["rows"], [{"assigned_to": REVIEWER}])

    def test_apollo_inserts_an_account_and_renames_it(self) -> None:
        status, body = self._post(
            "/v1/rows/insert",
            {
                "table": "users",
                "rows": [
                    {
                        "id": _ADMIN,
                        "name": "Operations Admin",
                        "email": "admin@example.com",
                        "user_type": "admin",
                    }
                ],
            },
            service="apollo",
        )
        self.assertEqual(status, 200)
        inserted = body["rows"][0]
        self.assertEqual(inserted["id"], _ADMIN)
        self.assertEqual(inserted["email"], "admin@example.com")
        self.assertEqual(inserted["user_type"], "admin")
        self.assertIsNone(inserted["token_hash"])
        self.assertRegex(inserted["created_at"], _WHEN)

        updated, count = self._post(
            "/v1/rows/update",
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": _ADMIN}],
                "set": {"name": "Ops Admin"},
                "require_count": 1,
            },
            service="apollo",
        )
        self.assertEqual(updated, 200)
        self.assertEqual(count, {"count": 1})

        _status, stored = self._post(
            "/v1/rows/select",
            {
                "table": "users",
                "columns": ["name", "email"],
                "filters": [{"column": "id", "op": "eq", "value": _ADMIN}],
                "limit": 1,
            },
            service="apollo",
        )
        self.assertEqual(stored, {"rows": [{"name": "Ops Admin", "email": "admin@example.com"}]})

    def test_apollo_inserts_a_patient_list_and_updates_it(self) -> None:
        created, _account = self._post(
            "/v1/rows/insert",
            {
                "table": "users",
                "rows": [
                    {
                        "id": _VERMONT,
                        "name": "Vermont Clinic",
                        "email": "office-vermont@example.com",
                        "user_type": "officer",
                        "practice_name": "Vermont Clinic",
                        "timezone": "America/New_York",
                    }
                ],
            },
            service="apollo",
        )
        self.assertEqual(created, 200)

        status, body = self._post(
            "/v1/rows/insert",
            {
                "table": "patients",
                "rows": [
                    {
                        "doctor_id": _VERMONT,
                        "patient_ids": [],
                    }
                ],
            },
            service="apollo",
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["rows"],
            [{"doctor_id": _VERMONT, "patient_ids": []}],
        )

        updated, count = self._post(
            "/v1/rows/update",
            {
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": _VERMONT}],
                "set": {"patient_ids": [PATIENT]},
                "require_count": 1,
            },
            service="apollo",
        )
        self.assertEqual(updated, 200)
        self.assertEqual(count, {"count": 1})

        _status, stored = self._post(
            "/v1/rows/select",
            {
                "table": "patients",
                "columns": ["patient_ids"],
                "filters": [{"column": "doctor_id", "op": "eq", "value": _VERMONT}],
                "limit": 1,
            },
            service="apollo",
        )
        self.assertEqual(stored, {"rows": [{"patient_ids": [PATIENT]}]})

    def test_milo_inserts_a_request_and_updates_its_notes(self) -> None:
        status, body = self._submit(_NOTES, "idem-notes", note="Low back pain, conservative care completed.")
        self.assertEqual(status, 200)
        request = body["results"][0]["rows"][0]
        workflow = body["results"][1]["rows"][0]
        self.assertEqual(request["id"], _NOTES)
        self.assertEqual(request["approval_status"], "pending")
        self.assertEqual(request["diagnosis"], "M54.5")
        self.assertEqual(request["requester_notes"], "Low back pain, conservative care completed.")
        self.assertEqual(request["procedures"][0]["code"], "99213")
        self.assertIsNone(request["procedures"][0]["denial_reason"])
        self.assertIsNone(request["last_reviewed_by"])
        self.assertIsNone(request["assigned_to"])
        self.assertRegex(request["created_at"], _WHEN)
        self.assertEqual(workflow["action"], "submitted")

        edited_snap = _snapshot(_NOTES, version=2, action="edited", changed_at="2026-11-25T18:05:00Z")
        edited_snap["request_record"] = _record(
            _NOTES,
            version=2,
            diagnosis="M51.16",
            note="Imaging requested after conservative care.",
        )
        updated, tx_body = self._post(
            "/v1/transactions",
            {
                "operations": [
                    {
                        "op": "update",
                        "table": "requests",
                        "filters": [{"column": "id", "op": "eq", "value": _NOTES}],
                        "set": {
                            "diagnosis": "M51.16",
                            "requester_notes": "Imaging requested after conservative care.",
                            "version": 2,
                        },
                        "require_count": 1,
                    },
                    {"op": "insert", "table": "request_workflows", "rows": [edited_snap]},
                ]
            },
            service="milo",
        )
        self.assertEqual(updated, 200)
        self.assertEqual(tx_body["results"][0], {"count": 1})

        _status, stored = self._post(
            "/v1/rows/select",
            {
                "table": "requests",
                "columns": ["diagnosis", "requester_notes", "approval_status"],
                "filters": [{"column": "id", "op": "eq", "value": _NOTES}],
                "limit": 1,
            },
            service="milo",
        )
        self.assertEqual(
            stored,
            {
                "rows": [
                    {
                        "diagnosis": "M51.16",
                        "requester_notes": "Imaging requested after conservative care.",
                        "approval_status": "pending",
                    }
                ]
            },
        )

    def test_apollo_deletes_a_patient_list(self) -> None:
        refused, refused_body = self._post(
            "/v1/rows/delete",
            {
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": HAWAII}],
                "require_count": 1,
            },
            service="milo",
        )
        self.assertEqual(refused, 400)
        self.assertEqual(refused_body["error"]["code"], "gaia_rejected")
        self.assertEqual(refused_body["error"]["message"], "Unknown table or column.")

        status, body = self._post(
            "/v1/rows/delete",
            {
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": HAWAII}],
                "require_count": 1,
            },
            service="apollo",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body, {"count": 1})

        _status, stored = self._post(
            "/v1/rows/select",
            {
                "table": "patients",
                "columns": ["doctor_id"],
                "filters": [{"column": "doctor_id", "op": "eq", "value": HAWAII}],
                "limit": 1,
            },
            service="apollo",
        )
        self.assertEqual(stored, {"rows": []})

        lost, lost_body = self._post(
            "/v1/rows/delete",
            {
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": HAWAII}],
                "require_count": 1,
            },
            service="apollo",
        )
        self.assertEqual(lost, 409)
        self.assertEqual(lost_body["error"]["code"], "row_count_mismatch")

    def test_apollo_deletes_an_account_after_its_patient_list(self) -> None:
        created, _account = self._post(
            "/v1/rows/insert",
            {
                "table": "users",
                "rows": [
                    {
                        "id": _DEPARTED,
                        "name": "Departed Office",
                        "email": "departed@example.com",
                        "user_type": "officer",
                        "practice_name": "Departed Office",
                        "timezone": "America/New_York",
                    }
                ],
            },
            service="apollo",
        )
        self.assertEqual(created, 200)
        listed, _patients = self._post(
            "/v1/rows/insert",
            {
                "table": "patients",
                "rows": [
                    {
                        "doctor_id": _DEPARTED,
                        "patient_ids": [],
                    }
                ],
            },
            service="apollo",
        )
        self.assertEqual(listed, 200)

        blocked, blocked_body = self._post(
            "/v1/rows/delete",
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": _DEPARTED}],
                "require_count": 1,
            },
            service="apollo",
        )
        self.assertEqual(blocked, 409)
        self.assertEqual(blocked_body["error"]["constraint"], "patients_doctor_id_fkey")

        refused, refused_body = self._post(
            "/v1/rows/delete",
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": _DEPARTED}],
                "require_count": 1,
            },
            service="milo",
        )
        self.assertEqual(refused, 400)
        self.assertEqual(refused_body["error"]["message"], "Unknown table or column.")

        status, body = self._post(
            "/v1/transactions",
            {
                "operations": [
                    {
                        "op": "delete",
                        "table": "patients",
                        "filters": [{"column": "doctor_id", "op": "eq", "value": _DEPARTED}],
                        "require_count": 1,
                    },
                    {
                        "op": "delete",
                        "table": "users",
                        "filters": [{"column": "id", "op": "eq", "value": _DEPARTED}],
                        "require_count": 1,
                    },
                ]
            },
            service="apollo",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["results"], [{"count": 1}, {"count": 1}])

        _status, stored = self._post(
            "/v1/rows/select",
            {
                "table": "users",
                "columns": ["id"],
                "filters": [{"column": "id", "op": "eq", "value": _DEPARTED}],
                "limit": 1,
            },
            service="apollo",
        )
        self.assertEqual(stored, {"rows": []})

    def _submit(self, request_id: str, idempotency_key: str, note: str | None = None) -> tuple[int, Any]:
        return self._post(
            "/v1/transactions",
            {
                "operations": [
                    {"op": "insert", "table": "requests", "rows": [_request(request_id, idempotency_key, note)]},
                    {"op": "insert", "table": "request_workflows", "rows": [_snapshot(request_id, note=note)]},
                ]
            },
            service="milo",
        )

    def _post(self, path: str, body: object, *, service: str) -> tuple[int, Any]:
        token = APOLLO_TOKEN if service == "apollo" else MILO_TOKEN
        request = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "X-Actor-Service": service,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)


def _pickup() -> dict[str, object]:
    return {
        "operations": [
            {
                "op": "update",
                "table": "requests",
                "filters": [
                    {"column": "id", "op": "eq", "value": _REQUEST},
                    {"column": "approval_status", "op": "eq", "value": "pending"},
                    {"column": "assigned_to", "op": "is_null"},
                    {"column": "version", "op": "eq", "value": 1},
                ],
                "set": {
                    "assigned_to": REVIEWER,
                    "assigned_at": "2026-11-25T18:10:00Z",
                    "version": 2,
                },
                "require_count": 1,
            },
            {
                "op": "insert",
                "table": "request_workflows",
                "rows": [
                    _snapshot(
                        _REQUEST,
                        version=2,
                        action="picked_up",
                        changed_by=REVIEWER,
                        changed_by_name="Nurse Reviewer",
                        changed_by_email="reviewer-nurse@example.com",
                        changed_at="2026-11-25T18:10:00Z",
                        assigned_to=REVIEWER,
                        assigned_at="2026-11-25T18:10:00Z",
                    )
                ],
            },
        ]
    }


if __name__ == "__main__":
    unittest.main()
