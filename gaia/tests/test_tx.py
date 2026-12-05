"""One call is one transaction: commit together, or roll back with no partial rows."""

from __future__ import annotations

import os
import subprocess
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from gaia.allowlist import MILO, AllowlistError
from gaia.auth import Caller
from gaia.sql import QueryError
from gaia.tx import DatabaseRefusal, RowCountMismatch, execute

ROOT = Path(__file__).resolve().parents[2]
APOLLO = Caller("apollo", "apollo_svc")
MILO_CALLER = Caller(MILO, "milo_svc")

OFFICER = "1a2b3c4d-5555-4666-8777-888899990000"
PATIENT = "6b9f1c2a-1111-4222-8333-444455556666"
REVIEWER = "2b3c4d5e-6666-4777-8888-999900001111"
HAWAII = "8d7c6b5a-4444-4555-8666-777788889999"

COVERAGE = "a11ce001-1111-4222-8333-444455556601"

SEED = """
INSERT INTO app.permissions (user_type, permissions) VALUES
  ('member', ARRAY['view_own_requests']),
  ('officer', ARRAY['submit_request', 'edit_request', 'withdraw_request', 'resubmit_request', 'view_practice_requests', 'view_clinical_note']),
  ('reviewer', ARRAY['view_queue', 'pick_up_request', 'decide_request', 'view_assigned', 'view_clinical_note', 'view_denial_reason']),
  ('admin', ARRAY['edit_request', 'withdraw_request', 'resubmit_request', 'reassign_request', 'view_all', 'view_clinical_note', 'view_denial_reason', 'view_audit', 'manage_permissions']);

INSERT INTO app.users (id, name, email, user_type, practice_name, timezone) VALUES
  ('6b9f1c2a-1111-4222-8333-444455556666', 'Alex Rivera', 'member@example.com', 'member', NULL, NULL),
  ('7c0e2d3b-2222-4333-8444-555566667777', 'Blake Chen', 'blake@example.com', 'member', NULL, NULL),
  ('1a2b3c4d-5555-4666-8777-888899990000', 'Maine Orthopedics', 'office-maine@example.com', 'officer', 'Maine Orthopedics', 'America/New_York'),
  ('8d7c6b5a-4444-4555-8666-777788889999', 'Hawaii Clinic', 'office-hawaii@example.com', 'officer', 'Hawaii Clinic', 'Pacific/Honolulu'),
  ('2b3c4d5e-6666-4777-8888-999900001111', 'Nurse Reviewer', 'reviewer-nurse@example.com', 'reviewer', NULL, NULL);

INSERT INTO app.patient_health_coverage (
  coverage_id, patient_id, health_plan_name, health_plan_id, coverage_start, coverage_end
) VALUES
  ('a11ce001-1111-4222-8333-444455556601', '6b9f1c2a-1111-4222-8333-444455556666', 'Oxbridge PPO', 'OXB-1001', '2020-01-01', '2028-12-31'),
  ('a11ce002-2222-4333-8444-555566667702', '7c0e2d3b-2222-4333-8444-555566667777', 'Oxbridge PPO', 'OXB-1002', '2020-01-01', '2028-12-31');

INSERT INTO app.patients (doctor_id, patient_ids) VALUES
  ('1a2b3c4d-5555-4666-8777-888899990000', ARRAY['6b9f1c2a-1111-4222-8333-444455556666']::uuid[]),
  ('8d7c6b5a-4444-4555-8666-777788889999', ARRAY[]::uuid[]),
  ('2b3c4d5e-6666-4777-8888-999900001111', ARRAY[]::uuid[]);
"""


class _Column:
    def __init__(self, name: str) -> None:
        self.name = name


class _Cursor:
    def __init__(self) -> None:
        self.statements: list[tuple[str, object]] = []
        self.outcomes: list[object] = []
        self.rowcount = -1
        self.description: list[_Column] | None = None
        self._rows: list[tuple[object, ...]] = []

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False

    def execute(self, sql: str, params: object = None) -> None:
        self.statements.append((sql, params))
        if sql.startswith("SET LOCAL ROLE"):
            return
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        kind, payload = outcome
        if kind == "rows":
            self.description, self._rows = payload
            self.rowcount = len(self._rows)
            return
        self.description = None
        self._rows = []
        self.rowcount = payload

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows


class _Transaction:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def __enter__(self) -> _Transaction:
        self.events.append("begin")
        return self

    def __exit__(self, exc_type: object, *_args: object) -> bool:
        self.events.append("rollback" if exc_type else "commit")
        return False


class _Connection:
    def __init__(self) -> None:
        self.events: list[str] = []
        self.cursor_obj = _Cursor()

    def transaction(self) -> _Transaction:
        return _Transaction(self.events)

    def cursor(self) -> _Cursor:
        return self.cursor_obj

    def rollback(self) -> None:
        self.events.append("connection-rollback")


class TransactionTest(unittest.TestCase):
    def test_a_successful_select_commits_and_returns_json_values(self) -> None:
        connection = _Connection()
        when = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
        connection.cursor_obj.outcomes.append(
            (
                "rows",
                (
                    [_Column("id"), _Column("created_at")],
                    [(uuid.UUID(PATIENT), when)],
                ),
            )
        )
        results = execute(
            connection,
            MILO_CALLER,
            [{"op": "select", "table": "requests", "columns": ["id", "created_at"], "limit": 1}],
        )
        self.assertEqual(
            results,
            [{"rows": [{"id": PATIENT, "created_at": "2026-11-25T18:00:00Z"}]}],
        )
        self.assertEqual(connection.events, ["begin", "commit"])
        self.assertEqual(connection.cursor_obj.statements[0][0], 'SET LOCAL ROLE "milo_svc"')

    def test_json_and_empty_arrays_are_bound_as_parameters(self) -> None:
        connection = _Connection()
        connection.cursor_obj.outcomes.append(("rows", ([_Column("request_id")], [("req",)])))
        execute(
            connection,
            MILO_CALLER,
            [
                {
                    "op": "insert",
                    "table": "request_workflows",
                    "rows": [{"request_id": "req", "request_record": {"id": "req"}}],
                }
            ],
        )
        _sql, params = connection.cursor_obj.statements[1]
        self.assertEqual(params[0], "req")
        self.assertIsInstance(params[1], Jsonb)
        self.assertEqual(params[1].obj, {"id": "req"})

        connection.cursor_obj.outcomes.append(("rows", ([_Column("user_type")], [])))
        execute(
            connection,
            APOLLO,
            [
                {
                    "op": "select",
                    "table": "permissions",
                    "columns": ["user_type"],
                    "filters": [{"column": "user_type", "op": "in", "value": []}],
                    "limit": 10,
                }
            ],
        )
        _sql, params = connection.cursor_obj.statements[-1]
        self.assertEqual(params[0], "{}")

    def test_require_count_mismatch_rolls_the_transaction_back(self) -> None:
        connection = _Connection()
        connection.cursor_obj.outcomes.append(("count", 0))
        with self.assertRaises(RowCountMismatch) as caught:
            execute(
                connection,
                APOLLO,
                [
                    {
                        "op": "update",
                        "table": "permissions",
                        "filters": [{"column": "user_type", "op": "eq", "value": "auditor"}],
                        "set": {"permissions": ["view_all"]},
                        "require_count": 1,
                    }
                ],
            )
        self.assertEqual(caught.exception.expected, 1)
        self.assertEqual(caught.exception.actual, 0)
        self.assertEqual(connection.events, ["begin", "rollback"])

    def test_a_later_refusal_and_a_database_error_roll_back(self) -> None:
        connection = _Connection()
        connection.cursor_obj.outcomes.append(("rows", ([_Column("user_type")], [("auditor",)])))
        with self.assertRaises(AllowlistError):
            execute(
                connection,
                APOLLO,
                [
                    {"op": "insert", "table": "permissions", "rows": [{"user_type": "auditor", "permissions": ["view_all"]}]},
                    {"op": "select", "table": "requests", "columns": ["id"], "limit": 1},
                ],
            )
        self.assertEqual(connection.events, ["begin", "rollback"])

        connection.events.clear()
        connection.cursor_obj.outcomes.append(
            psycopg.errors.UniqueViolation('duplicate key value violates unique constraint "permissions_pkey" SECRET')
        )
        with self.assertRaises(DatabaseRefusal) as caught:
            execute(
                connection,
                APOLLO,
                [{"op": "insert", "table": "permissions", "rows": [{"user_type": "auditor", "permissions": ["view_all"]}]}],
            )
        self.assertEqual(caught.exception.sqlstate, "23505")
        self.assertNotIn("SECRET", str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        self.assertEqual(connection.events, ["begin", "rollback", "connection-rollback"])

    def test_a_call_that_cannot_run_does_not_open_a_transaction(self) -> None:
        connection = _Connection()
        with self.assertRaises(QueryError):
            execute(connection, Caller("apollo", "milo_svc"), [{"op": "select", "table": "permissions", "columns": ["user_type"], "limit": 1}])
        with self.assertRaises(QueryError):
            execute(connection, APOLLO, [])
        self.assertEqual(connection.events, [])


def _request(request_id: str, idempotency_key: str | None, note: str | None = None) -> dict[str, object]:
    row: dict[str, object] = {
        "id": request_id,
        "patient_id": PATIENT,
        "requester_id": OFFICER,
        "practice_name": "Maine Orthopedics",
        "procedures": [
            {"line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": None}
        ],
        "diagnosis": "M54.5",
        "date_of_service": "2026-12-01",
        "coverage_id": COVERAGE,
        "approval_status": "pending",
        "version": 1,
    }
    if idempotency_key is not None:
        row["idempotency_key"] = idempotency_key
    if note is not None:
        row["requester_notes"] = note
    return row


def _record(
    request_id: str,
    *,
    version: int = 1,
    diagnosis: str = "M54.5",
    note: str | None = None,
    assigned_to: str | None = None,
    assigned_at: str | None = None,
) -> dict[str, object]:
    return {
        "id": request_id,
        "version": version,
        "patient_id": PATIENT,
        "requester_id": OFFICER,
        "practice_name": "Maine Orthopedics",
        "diagnosis": diagnosis,
        "date_of_service": "2026-12-01",
        "coverage_id": COVERAGE,
        "coverage_note": None,
        "requester_notes": note,
        "approval_status": "pending",
        "assigned_to": assigned_to,
        "assigned_at": assigned_at,
        "last_reviewed_by": None,
        "last_reviewed_at": None,
        "procedures": [
            {"line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": None}
        ],
    }


def _snapshot(
    request_id: str,
    *,
    version: int = 1,
    action: str = "submitted",
    changed_by: str = OFFICER,
    changed_by_name: str = "Maine Orthopedics",
    changed_by_email: str = "office-maine@example.com",
    changed_at: str = "2026-11-25T18:00:00Z",
    note: str | None = None,
    assigned_to: str | None = None,
    assigned_at: str | None = None,
) -> dict[str, object]:
    return {
        "request_id": request_id,
        "version": version,
        "action": action,
        "actor_kind": "user",
        "changed_by": changed_by,
        "changed_by_name": changed_by_name,
        "changed_by_email": changed_by_email,
        "changed_at": changed_at,
        "editor_notes": None,
        "request_record": _record(
            request_id,
            version=version,
            note=note,
            assigned_to=assigned_to,
            assigned_at=assigned_at,
        ),
    }


class PostgresTest(unittest.TestCase):
    connection: psycopg.Connection
    owner: psycopg.Connection

    @classmethod
    def setUpClass(cls) -> None:
        cls.container = f"prior-auth-gaia-{os.getpid()}"
        cls.addClassCleanup(cls._remove_container)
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
        schema = (ROOT / "db" / "migrations" / "001_schema.sql").read_text()
        _psql(cls.container, schema)
        _psql(
            cls.container,
            "CREATE ROLE gaia LOGIN NOINHERIT; GRANT apollo_svc TO gaia; GRANT milo_svc TO gaia;",
        )
        _psql(cls.container, SEED)
        port = _published_port(cls.container)
        cls.connection = psycopg.connect(host="127.0.0.1", port=port, user="gaia", dbname="prior_auth")
        cls.owner = psycopg.connect(host="127.0.0.1", port=port, user="postgres", dbname="prior_auth", autocommit=True)
        cls.addClassCleanup(cls.connection.close)
        cls.addClassCleanup(cls.owner.close)

    @classmethod
    def _remove_container(cls) -> None:
        subprocess.run(["docker", "rm", "-f", cls.container], capture_output=True, check=False)

    def test_the_login_role_can_read_only_inside_its_transaction(self) -> None:
        with self.assertRaises(psycopg.Error) as caught:
            self.connection.execute("SELECT user_type FROM app.permissions")
        self.connection.rollback()
        self.assertEqual(caught.exception.sqlstate, "42501")

        results = execute(
            self.connection,
            APOLLO,
            [{"op": "select", "table": "permissions", "columns": ["user_type"], "order_by": [{"column": "user_type", "dir": "asc"}], "limit": 10}],
        )
        self.assertEqual(
            [row["user_type"] for row in results[0]["rows"]],
            ["admin", "member", "officer", "reviewer"],
        )

    def test_submit_pickup_and_a_second_pickup(self) -> None:
        request_id = "9c0d1e2f-3333-4444-8555-666677778888"
        results = execute(
            self.connection,
            MILO_CALLER,
            [
                {"op": "insert", "table": "requests", "rows": [_request(request_id, "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d")]},
                {"op": "insert", "table": "request_workflows", "rows": [_snapshot(request_id)]},
            ],
        )
        request = results[0]["rows"][0]
        workflow = results[1]["rows"][0]
        self.assertEqual(request["approval_status"], "pending")
        self.assertEqual(request["date_of_service"], "2026-12-01")
        self.assertIsNone(request["requester_notes"])
        self.assertIsNone(request["last_reviewed_by"])
        self.assertIsNone(request["assigned_to"])
        self.assertEqual(request["version"], 1)
        self.assertRegex(request["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
        self.assertEqual(request["procedures"][0]["code"], "99213")
        self.assertIsNone(request["procedures"][0]["denial_reason"])
        self.assertEqual(workflow["action"], "submitted")
        self.assertEqual(self._scalar("SELECT count(*) FROM app.requests WHERE id = %s", (request_id,)), 1)

        picked = execute(
            self.connection,
            MILO_CALLER,
            [
                {
                    "op": "update",
                    "table": "requests",
                    "filters": [
                        {"column": "id", "op": "eq", "value": request_id},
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
                            request_id,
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
            ],
        )
        self.assertEqual(picked[0], {"count": 1})

        with self.assertRaises(RowCountMismatch):
            execute(
                self.connection,
                MILO_CALLER,
                [
                    {
                        "op": "update",
                        "table": "requests",
                        "filters": [
                            {"column": "id", "op": "eq", "value": request_id},
                            {"column": "assigned_to", "op": "is_null"},
                        ],
                        "set": {
                            "assigned_to": REVIEWER,
                            "assigned_at": "2026-11-25T18:20:00Z",
                            "version": 3,
                        },
                        "require_count": 1,
                    }
                ],
            )
        self.assertEqual(
            self._scalar("SELECT assigned_to::text FROM app.requests WHERE id = %s", (request_id,)),
            REVIEWER,
        )

    def test_a_later_refusal_leaves_no_row(self) -> None:
        with self.assertRaises(AllowlistError):
            execute(
                self.connection,
                APOLLO,
                [
                    {"op": "insert", "table": "permissions", "rows": [{"user_type": "auditor", "permissions": ["view_all"]}]},
                    {"op": "select", "table": "requests", "columns": ["id"], "limit": 1},
                ],
            )
        self.assertEqual(self._scalar("SELECT count(*) FROM app.permissions WHERE user_type = 'auditor'"), 0)
        # The connection is usable for the next call.
        execute(
            self.connection,
            APOLLO,
            [{"op": "select", "table": "permissions", "columns": ["user_type"], "limit": 1}],
        )

    def test_a_shortened_steps_array_and_a_missing_workflow_roll_back(self) -> None:
        request_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa11"
        execute(
            self.connection,
            MILO_CALLER,
            [
                {"op": "insert", "table": "requests", "rows": [_request(request_id, "idem-11")]},
                {"op": "insert", "table": "request_workflows", "rows": [_snapshot(request_id)]},
            ],
        )
        with self.assertRaises(AllowlistError):
            execute(
                self.connection,
                MILO_CALLER,
                [
                    {
                        "op": "update",
                        "table": "request_workflows",
                        "filters": [{"column": "request_id", "op": "eq", "value": request_id}],
                        "set": {"editor_notes": "SECRET-NOTE"},
                        "require_count": 1,
                    }
                ],
            )
        self.assertEqual(
            self._scalar("SELECT editor_notes FROM app.request_workflows WHERE request_id = %s", (request_id,)),
            None,
        )
        self.assertEqual(
            self._scalar("SELECT count(*) FROM app.request_workflows WHERE request_id = %s", (request_id,)),
            1,
        )

        orphan = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa12"
        with self.assertRaises(DatabaseRefusal) as missing:
            execute(
                self.connection,
                MILO_CALLER,
                [{"op": "insert", "table": "requests", "rows": [_request(orphan, "idem-12", note="SECRET-NOTE-xyz")]}],
            )
        self.assertEqual(missing.exception.constraint, "requests_workflow_required")
        self.assertNotIn("SECRET-NOTE-xyz", str(missing.exception))
        self.assertIsNone(missing.exception.__cause__)
        self.assertEqual(self._scalar("SELECT count(*) FROM app.requests WHERE id = %s", (orphan,)), 0)

    def test_filters_bind_citext_uuid_arrays_and_bad_values(self) -> None:
        found = execute(
            self.connection,
            MILO_CALLER,
            [
                {
                    "op": "select",
                    "table": "users",
                    "columns": ["email"],
                    "filters": [{"column": "email", "op": "eq", "value": "Office-Maine@Example.com"}],
                    "limit": 5,
                }
            ],
        )
        self.assertEqual(found[0]["rows"], [{"email": "office-maine@example.com"}])

        matched = execute(
            self.connection,
            MILO_CALLER,
            [
                {
                    "op": "select",
                    "table": "patient_health_coverage",
                    "columns": ["patient_id"],
                    "filters": [{"column": "patient_id", "op": "in", "value": [PATIENT, "00000000-0000-4000-8000-000000000000"]}],
                    "limit": 5,
                }
            ],
        )
        self.assertEqual(matched[0]["rows"], [{"patient_id": PATIENT}])

        empty = execute(
            self.connection,
            APOLLO,
            [
                {
                    "op": "select",
                    "table": "permissions",
                    "columns": ["user_type"],
                    "filters": [{"column": "user_type", "op": "in", "value": []}],
                    "limit": 5,
                }
            ],
        )
        self.assertEqual(empty[0]["rows"], [])

        updated = execute(
            self.connection,
            APOLLO,
            [
                {
                    "op": "update",
                    "table": "patients",
                    "filters": [{"column": "doctor_id", "op": "eq", "value": HAWAII}],
                    "set": {"patient_ids": [PATIENT]},
                    "require_count": 1,
                }
            ],
        )
        self.assertEqual(updated, [{"count": 1}])
        self.assertEqual(
            self._scalar("SELECT patient_ids::text FROM app.patients WHERE doctor_id = %s", (HAWAII,)),
            "{" + PATIENT + "}",
        )

        with self.assertRaises(DatabaseRefusal) as bad_uuid:
            execute(
                self.connection,
                MILO_CALLER,
                [
                    {
                        "op": "select",
                        "table": "requests",
                        "columns": ["id"],
                        "filters": [{"column": "id", "op": "eq", "value": "not-a-uuid"}],
                        "limit": 1,
                    }
                ],
            )
        self.assertEqual(bad_uuid.exception.sqlstate, "22P02")
        self.assertIsNone(bad_uuid.exception.constraint)

    def _scalar(self, sql: str, params: tuple[object, ...] = ()) -> object:
        with self.owner.cursor() as cursor:
            cursor.execute(sql, params)
            row = cursor.fetchone()
        assert row is not None
        return row[0]


def _wait_until_ready(container: str) -> None:
    for _ in range(40):
        result = subprocess.run(
            ["docker", "exec", container, "psql", "-U", "postgres", "-d", "prior_auth", "-c", "SELECT 1"],
            capture_output=True,
        )
        if result.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError("postgres did not become ready")


def _published_port(container: str) -> int:
    result = subprocess.run(["docker", "port", container, "5432"], check=True, capture_output=True, text=True)
    return int(result.stdout.splitlines()[0].rsplit(":", 1)[1])


def _psql(container: str, sql: str) -> None:
    result = subprocess.run(
        ["docker", "exec", "-i", container, "psql", "-U", "postgres", "-d", "prior_auth", "-v", "ON_ERROR_STOP=1"],
        input=sql,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr)


if __name__ == "__main__":
    unittest.main()
