"""The CLI calls a running Milo and prints the response."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from typing import Any
from unittest.mock import patch

from milo.cli import main

TOKEN = "example-officer-token"
PATIENT = "6b9f1c2a-1111-4222-8333-444455556666"
NOTES = "Low back pain, conservative care completed."
KEY = "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d"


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
    def test_health_sends_no_credential(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["authorization"] = request.get_header("Authorization")
            seen["data"] = request.data
            seen["timeout"] = timeout
            return _Response(200, {"ok": True})

        stdout, code = _run(["--url", "http://milo:8082/", "health"], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {"ok": True})
        self.assertEqual(seen["url"], "http://milo:8082/healthz")
        self.assertIsNone(seen["authorization"])
        self.assertIsNone(seen["data"])
        self.assertEqual(seen["timeout"], 30)

    def test_submit_sends_the_example_body_and_does_not_print_the_token(self) -> None:
        seen: dict[str, Any] = {}
        filed = {
            "id": "9c0d1e2f-3333-4444-8555-666677778888",
            "date_of_service": "2026-12-01",
            "diagnosis": "M54.5",
            "approval_status": "pending",
            "patient_id": PATIENT,
            "health_plan_id": "OXB-1001",
            "coverage_note": None,
            "requester_notes": NOTES,
        }

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["authorization"] = request.get_header("Authorization")
            seen["idempotency_key"] = request.get_header("Idempotency-key")
            seen["body"] = json.loads(request.data.decode())
            return _Response(201, filed)

        stdout, code = _run(
            [
                "submit",
                PATIENT,
                "--diagnosis",
                "M54.5",
                "--date-of-service",
                "2026-12-01",
                "--procedure",
                "99213",
                "cpt",
                "1",
                "--procedure",
                "72148",
                "cpt",
                "1",
                "--requester-notes",
                NOTES,
                "--idempotency-key",
                KEY,
                "--token",
                TOKEN,
            ],
            opener=opener,
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["id"], filed["id"])
        self.assertNotIn(TOKEN, stdout)
        self.assertEqual(seen["url"], "http://127.0.0.1:8082/v1/authorizations")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["authorization"], f"Bearer {TOKEN}")
        self.assertEqual(seen["idempotency_key"], KEY)
        self.assertEqual(
            seen["body"],
            {
                "patient_id": PATIENT,
                "diagnosis": "M54.5",
                "date_of_service": "2026-12-01",
                "procedures": [
                    {"code": "99213", "code_system": "cpt", "units": 1},
                    {"code": "72148", "code_system": "cpt", "units": 1},
                ],
                "requester_notes": NOTES,
            },
        )

    def test_submit_omits_notes_and_the_idempotency_key_when_they_are_absent(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["idempotency_key"] = request.get_header("Idempotency-key")
            seen["body"] = json.loads(request.data.decode())
            seen["authorization"] = request.get_header("Authorization")
            return _Response(201, {"id": "9c0d1e2f-3333-4444-8555-666677778888", "approval_status": "pending"})

        stdout, code = _run(
            [
                "submit",
                PATIENT,
                "--diagnosis",
                "M54.5",
                "--date-of-service",
                "2026-12-01",
                "--procedure",
                "99213",
                "cpt",
                "1",
            ],
            opener=opener,
            env={"MILO_SESSION": TOKEN, "MILO_URL": "http://milo:8082"},
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["approval_status"], "pending")
        self.assertNotIn(TOKEN, stdout)
        self.assertEqual(seen["url"], "http://milo:8082/v1/authorizations")
        self.assertEqual(seen["authorization"], f"Bearer {TOKEN}")
        self.assertIsNone(seen["idempotency_key"])
        self.assertNotIn("requester_notes", seen["body"])
        self.assertEqual(seen["body"]["procedures"], [{"code": "99213", "code_system": "cpt", "units": 1}])

    def test_a_missing_token_names_the_variable_and_calls_nobody(self) -> None:
        def opener(request: Any, timeout: int = 30) -> _Response:
            raise AssertionError("the client was called")

        stderr, code = _run(
            [
                "submit",
                PATIENT,
                "--diagnosis",
                "M54.5",
                "--date-of-service",
                "2026-12-01",
                "--procedure",
                "99213",
                "cpt",
                "1",
            ],
            opener=opener,
            stderr=True,
        )
        self.assertEqual(code, 2)
        self.assertEqual(stderr, "missing MILO_SESSION\n")

    def test_units_that_are_not_a_whole_number_are_refused_before_the_call(self) -> None:
        def opener(request: Any, timeout: int = 30) -> _Response:
            raise AssertionError("the client was called")

        stderr, code = _run(
            [
                "submit",
                PATIENT,
                "--diagnosis",
                "M54.5",
                "--date-of-service",
                "2026-12-01",
                "--procedure",
                "99213",
                "cpt",
                "1.5",
                "--token",
                TOKEN,
            ],
            opener=opener,
            stderr=True,
        )
        self.assertEqual(code, 2)
        self.assertEqual(stderr, "Units must be a whole number.\n")
        self.assertNotIn(TOKEN, stderr)
        self.assertNotIn("1.5", stderr)

    def test_a_refusal_prints_every_issue_and_not_the_token_or_the_note(self) -> None:
        def opener(request: Any, timeout: int = 30) -> _Response:
            body = json.dumps(
                {
                    "error": {
                        "code": "submission_invalid",
                        "message": "The submission was rejected. Fix the issues listed and resubmit.",
                        "issues": [
                            {
                                "field": "patient_id",
                                "code": "patient_not_linked",
                                "message": "This patient is not on the office list.",
                            }
                        ],
                    }
                }
            ).encode()
            raise urllib.error.HTTPError(request.full_url, 422, "Unprocessable Entity", {}, io.BytesIO(body))

        stderr, code = _run(
            [
                "submit",
                PATIENT,
                "--diagnosis",
                "M54.5",
                "--date-of-service",
                "2026-12-01",
                "--procedure",
                "99213",
                "cpt",
                "1",
                "--requester-notes",
                NOTES,
                "--token",
                TOKEN,
            ],
            opener=opener,
            stderr=True,
        )
        self.assertEqual(code, 1)
        parsed = json.loads(stderr)
        self.assertEqual(parsed["error"]["issues"][0]["code"], "patient_not_linked")
        self.assertNotIn(TOKEN, stderr)
        self.assertNotIn(NOTES, stderr)

    def test_list_sends_the_filters_and_view_reads_one_request(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["authorization"] = request.get_header("Authorization")
            seen["data"] = request.data
            if request.full_url.endswith(PATIENT):
                return _Response(200, {"id": PATIENT, "approval_status": "pending"})
            return _Response(200, {"requests": [{"id": PATIENT, "approval_status": "pending"}]})

        stdout, code = _run(
            ["list", "--approval-status", "pending", "--limit", "1", "--token", TOKEN],
            opener=opener,
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), [{"id": PATIENT, "approval_status": "pending"}])
        self.assertNotIn(TOKEN, stdout)
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["authorization"], f"Bearer {TOKEN}")
        self.assertIsNone(seen["data"])
        self.assertIn("/v1/authorizations?", seen["url"])
        self.assertIn("approval_status=pending", seen["url"])
        self.assertIn("limit=1", seen["url"])

        one, one_code = _run(["view", PATIENT, "--token", TOKEN], opener=opener)
        self.assertEqual(one_code, 0)
        self.assertEqual(json.loads(one), {"id": PATIENT, "approval_status": "pending"})
        self.assertEqual(seen["url"], f"http://127.0.0.1:8082/v1/authorizations/{PATIENT}")
        self.assertNotIn(TOKEN, one)

    def test_an_unreachable_milo_names_no_address(self) -> None:
        def opener(request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.URLError("connection refused")

        stderr, code = _run(["--url", "http://127.0.0.1:9", "health"], opener=opener, stderr=True)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stderr)["error"]["code"], "unavailable")
        self.assertNotIn("127.0.0.1", stderr)


def _run(
    argv: list[str],
    *,
    opener: Any,
    stderr: bool = False,
    env: dict[str, str] | None = None,
) -> tuple[str, int]:
    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()
    with patch.dict(os.environ, {} if env is None else env, clear=True):
        code = main(argv, opener=opener, stdout=stdout_buffer, stderr=stderr_buffer)
    return (stderr_buffer.getvalue() if stderr else stdout_buffer.getvalue()), code
