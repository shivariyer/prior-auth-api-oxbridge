"""The CLI shows the allowlist and sends the storage calls."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import patch

from gaia.cli import main

MILO_TOKEN = "milo-service-token"


class _Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = json.dumps(body).encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


class CliTest(unittest.TestCase):
    def test_tables_and_describe_stay_inside_the_allowlist(self) -> None:
        stdout, code = _run(["--service", "milo", "tables"])
        self.assertEqual(code, 0)
        self.assertIn("requests", stdout)
        self.assertIn("request_workflows", stdout)
        self.assertNotIn("permissions", stdout)

        described, code = _run(["--service", "milo", "describe", "users"])
        self.assertEqual(code, 0)
        self.assertIn("email", described)
        self.assertIn("citext", described)
        self.assertNotIn("token_hash", described)

        missing, code = _run(["--service", "milo", "describe", "permissions"], stderr=True)
        self.assertEqual(code, 1)
        self.assertEqual(missing, "Unknown table or column.\n")

    def test_select_sends_filters_and_prints_rows(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["authorization"] = request.get_header("Authorization")
            seen["actor"] = request.get_header("X-actor-service")
            seen["body"] = json.loads(request.data.decode())
            seen["timeout"] = timeout
            return _Response(200, {"rows": [{"id": "req-1", "approval_status": "pending"}]})

        stdout, code = _run(
            [
                "--service", "milo",
                "--token", MILO_TOKEN,
                "select", "requests",
                "--columns", "id,approval_status",
                "--where", "approval_status=eq:pending",
                "--where", "last_reviewed_by=is_null",
                "--where", "approval_status=in:pending,expired",
                "--order", "created_at:asc",
                "--limit", "10",
            ],
            opener=opener,
        )
        self.assertEqual(code, 0)
        self.assertIn("req-1", stdout)
        self.assertIn("pending", stdout)
        self.assertNotIn(MILO_TOKEN, stdout)
        self.assertEqual(seen["url"], "http://127.0.0.1:8080/v1/rows/select")
        self.assertEqual(seen["authorization"], f"Bearer {MILO_TOKEN}")
        self.assertEqual(seen["actor"], "milo")
        self.assertEqual(
            seen["body"],
            {
                "table": "requests",
                "columns": ["id", "approval_status"],
                "filters": [
                    {"column": "approval_status", "op": "eq", "value": "pending"},
                    {"column": "last_reviewed_by", "op": "is_null"},
                    {"column": "approval_status", "op": "in", "value": ["pending", "expired"]},
                ],
                "order_by": [{"column": "created_at", "dir": "asc"}],
                "limit": 10,
                "offset": 0,
            },
        )

    def test_a_refusal_prints_the_error_body_and_not_the_token(self) -> None:
        secret = "SECRET-NOTE"

        def opener(request: Any, timeout: int = 30) -> _Response:
            body = json.dumps(
                {"error": {"code": "constraint_violation", "message": "The statement violates a constraint.", "issues": [], "constraint": "requests_notes_length"}}
            ).encode()
            raise urllib.error.HTTPError(request.full_url, 409, "Conflict", {}, io.BytesIO(body))

        stderr, code = _run(
            ["--token", MILO_TOKEN, "select", "requests", "--columns", "id", "--where", f"requester_notes=eq:{secret}"],
            opener=opener,
            stderr=True,
        )
        self.assertEqual(code, 1)
        self.assertIn("requests_notes_length", stderr)
        self.assertNotIn(secret, stderr)
        self.assertNotIn(MILO_TOKEN, stderr)

    def test_insert_update_and_transaction_use_their_routes(self) -> None:
        seen: list[tuple[str, Any]] = []

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen.append((request.full_url, json.loads(request.data.decode())))
            if request.full_url.endswith("/update"):
                return _Response(200, {"count": 1})
            if request.full_url.endswith("/transactions"):
                return _Response(200, {"results": [{"count": 1}]})
            return _Response(200, {"rows": [{"user_type": "auditor"}]})

        with tempfile.TemporaryDirectory() as directory:
            row = Path(directory) / "row.json"
            ops = Path(directory) / "ops.json"
            row.write_text(json.dumps({"user_type": "auditor", "permissions": ["view_all"]}), encoding="utf-8")
            ops.write_text(
                json.dumps({"operations": [{"op": "update", "table": "permissions", "filters": [], "set": {}}]}),
                encoding="utf-8",
            )
            inserted, code = _run(["--service", "apollo", "--token", "apollo-token", "insert", "permissions", "--file", str(row)], opener=opener)
            updated, update_code = _run(
                [
                    "--service", "apollo",
                    "--token", "apollo-token",
                    "update", "permissions",
                    "--set", "permissions=[\"view_all\"]",
                    "--where", "user_type=eq:auditor",
                    "--require-count", "1",
                ],
                opener=opener,
            )
            ran, run_code = _run(
                ["--service", "apollo", "--token", "apollo-token", "transaction", "--file", str(ops)],
                opener=opener,
            )
        self.assertEqual((code, update_code, run_code), (0, 0, 0))
        self.assertIn("auditor", inserted)
        self.assertIn('"count": 1', updated)
        self.assertEqual(seen[0][0], "http://127.0.0.1:8080/v1/rows/insert")
        self.assertEqual(seen[0][1]["rows"], [{"user_type": "auditor", "permissions": ["view_all"]}])
        self.assertEqual(seen[1][1]["set"], {"permissions": ["view_all"]})
        self.assertEqual(seen[1][1]["require_count"], 1)
        self.assertEqual(seen[2][0], "http://127.0.0.1:8080/v1/transactions")
        self.assertEqual(seen[2][1]["operations"][0]["op"], "update")

    def test_delete_uses_its_route(self) -> None:
        seen: list[tuple[str, Any]] = []

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen.append((request.full_url, json.loads(request.data.decode())))
            return _Response(200, {"count": 1})

        stdout, code = _run(
            [
                "--service", "apollo",
                "--token", "apollo-token",
                "delete", "patients",
                "--where", "doctor_id=eq:8d7c6b5a-4444-4555-8666-777788889999",
                "--require-count", "1",
            ],
            opener=opener,
        )
        self.assertEqual(code, 0)
        self.assertIn('"count": 1', stdout)
        self.assertEqual(seen[0][0], "http://127.0.0.1:8080/v1/rows/delete")
        self.assertEqual(seen[0][1]["require_count"], 1)
        self.assertEqual(seen[0][1]["filters"][0]["column"], "doctor_id")

    def test_a_permission_list_is_printed_in_full(self) -> None:
        permissions = [
            "reassign_request",
            "view_all",
            "view_clinical_note",
            "view_denial_reason",
            "view_audit",
            "manage_permissions",
        ]

        def opener(request: Any, timeout: int = 30) -> _Response:
            return _Response(200, {"rows": [{"user_type": "admin", "permissions": permissions}]})

        stdout, code = _run(
            [
                "--service", "apollo",
                "--token", "apollo-token",
                "select", "permissions",
                "--columns", "permissions",
                "--where", "user_type=eq:admin",
            ],
            opener=opener,
        )
        self.assertEqual(code, 0)
        self.assertIn(", ".join(permissions), stdout)
        self.assertNotIn("…", stdout)

    def test_a_long_note_is_shortened(self) -> None:
        note = "Low back pain. " * 8

        def opener(request: Any, timeout: int = 30) -> _Response:
            return _Response(200, {"rows": [{"requester_notes": note}]})

        stdout, code = _run(
            ["--token", MILO_TOKEN, "select", "requests", "--columns", "requester_notes"],
            opener=opener,
        )
        self.assertEqual(code, 0)
        self.assertIn("…", stdout)
        self.assertNotIn(note, stdout)

    def test_a_missing_token_names_the_variable(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            stderr, code = _run(["--service", "milo", "health"], stderr=True, opener=lambda *_args, **_kwargs: None)
        self.assertEqual(code, 2)
        self.assertIn("GAIA_MILO_TOKEN", stderr)
        self.assertNotIn("Bearer", stderr)


def _run(
    argv: list[str],
    *,
    opener: Any = None,
    stderr: bool = False,
) -> tuple[str, int]:
    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()
    code = main(argv, opener=opener or _unused, stdout=stdout_buffer, stderr=stderr_buffer)
    return (stderr_buffer.getvalue() if stderr else stdout_buffer.getvalue()), code


def _unused(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("this command does not call Gaia")


if __name__ == "__main__":
    unittest.main()
