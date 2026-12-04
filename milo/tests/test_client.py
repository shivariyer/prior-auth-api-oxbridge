"""The Milo client calls health with no token and files a request with one."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from typing import Any

from milo.client import MiloClient, MiloError

TOKEN = "example-officer-token"
PATIENT = "6b9f1c2a-1111-4222-8333-444455556666"
NOTES = "Low back pain, conservative care completed."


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


class ClientTest(unittest.TestCase):
    def test_health_sends_no_credential(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["authorization"] = request.get_header("Authorization")
            seen["data"] = request.data
            seen["timeout"] = timeout
            return _Response(200, {"ok": True})

        client = MiloClient("http://milo:8082/", opener)
        self.assertEqual(client.health(), {"ok": True})
        self.assertEqual(client.base_url, "http://milo:8082")
        self.assertEqual(seen["url"], "http://milo:8082/healthz")
        self.assertIsNone(seen["authorization"])
        self.assertIsNone(seen["data"])
        self.assertEqual(seen["timeout"], 30)

    def test_submit_posts_the_body_the_bearer_token_and_the_idempotency_key(self) -> None:
        seen: dict[str, Any] = {}
        submission = {
            "patient_id": PATIENT,
            "diagnosis": "M54.5",
            "date_of_service": "2026-12-01",
            "requester_notes": NOTES,
            "procedures": [
                {"code": "99213", "code_system": "cpt", "units": 1},
                {"code": "72148", "code_system": "cpt", "units": 1},
            ],
        }

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["authorization"] = request.get_header("Authorization")
            seen["idempotency_key"] = request.get_header("Idempotency-key")
            seen["content_type"] = request.get_header("Content-type")
            seen["body"] = json.loads(request.data.decode())
            seen["timeout"] = timeout
            return _Response(201, {"id": "9c0d1e2f-3333-4444-8555-666677778888", "approval_status": "pending"})

        filed = MiloClient("http://milo:8082", opener).submit(
            TOKEN,
            submission,
            idempotency_key="8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d",
        )
        self.assertEqual(filed["approval_status"], "pending")
        self.assertEqual(seen["url"], "http://milo:8082/v1/authorizations")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["authorization"], f"Bearer {TOKEN}")
        self.assertEqual(seen["idempotency_key"], "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d")
        self.assertEqual(seen["content_type"], "application/json")
        self.assertEqual(seen["body"], submission)
        self.assertEqual(seen["timeout"], 30)

        MiloClient("http://milo:8082", opener).submit(TOKEN, {"patient_id": PATIENT, "procedures": []})
        self.assertIsNone(seen["idempotency_key"])

    def test_list_and_view_send_get_and_the_bearer_token(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["authorization"] = request.get_header("Authorization")
            seen["data"] = request.data
            if request.full_url.endswith(PATIENT):
                return _Response(200, {"id": PATIENT, "approval_status": "pending"})
            return _Response(200, {"requests": []})

        client = MiloClient("http://milo:8082", opener)
        listed = client.list_requests(TOKEN, [("approval_status", "pending")])
        viewed = client.view_request(TOKEN, PATIENT)
        self.assertEqual(listed, {"requests": []})
        self.assertEqual(viewed["id"], PATIENT)
        self.assertEqual(seen["url"], f"http://milo:8082/v1/authorizations/{PATIENT}")
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["authorization"], f"Bearer {TOKEN}")
        self.assertIsNone(seen["data"])

    def test_a_refusal_keeps_every_issue_and_not_the_token(self) -> None:
        issue = {
            "field": "procedures[0].units",
            "code": "units_too_high",
            "message": "Procedure 99213 lists 40 units. Enter 30 or fewer.",
        }

        def opener(request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.HTTPError(
                request.full_url,
                422,
                "Unprocessable Entity",
                hdrs=None,
                fp=io.BytesIO(
                    json.dumps(
                        {
                            "error": {
                                "code": "submission_invalid",
                                "message": "The submission was rejected. Fix the issues listed and resubmit.",
                                "issues": [issue],
                            }
                        }
                    ).encode()
                ),
            )

        with self.assertRaises(MiloError) as caught:
            MiloClient("http://milo:8082", opener).submit(TOKEN, {"requester_notes": NOTES})
        error = caught.exception
        self.assertEqual(error.status, 422)
        self.assertEqual(str(error), "submission_invalid")
        self.assertEqual(error.issues, [issue])
        self.assertNotIn(TOKEN, error.message)
        self.assertNotIn(NOTES, json.dumps(error.body()))
        self.assertIsNone(error.__cause__)

    def test_an_unreadable_or_unreachable_milo_hides_the_address_and_the_token(self) -> None:
        def refused(request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.HTTPError(request.full_url, 500, "Error", hdrs=None, fp=io.BytesIO(b"<html>secret"))

        with self.assertRaises(MiloError) as caught:
            MiloClient("http://milo:8082", refused).health()
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(caught.exception.code, "internal_error")
        self.assertNotIn("secret", caught.exception.message)

        def down(_request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.URLError("connection refused")

        with self.assertRaises(MiloError) as caught:
            MiloClient("http://127.0.0.1:9", down).submit(TOKEN, {"requester_notes": NOTES})
        self.assertEqual((caught.exception.status, caught.exception.code), (0, "unavailable"))
        self.assertNotIn(TOKEN, caught.exception.message)
        self.assertNotIn(NOTES, caught.exception.message)
        self.assertNotIn("127.0.0.1", caught.exception.message)
        self.assertIsNone(caught.exception.__cause__)

        def garbled(_request: Any, timeout: int = 30) -> _Response:
            class _Raw:
                def read(self) -> bytes:
                    return b"["

                def __enter__(self) -> _Raw:
                    return self

                def __exit__(self, *_args: object) -> bool:
                    return False

            return _Raw()

        with self.assertRaises(MiloError) as caught:
            MiloClient("http://milo:8082", garbled).health()
        self.assertEqual(caught.exception.code, "unavailable")
        self.assertNotIn("[", caught.exception.message)
