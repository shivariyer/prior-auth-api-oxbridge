"""The CLI calls a running Apollo and prints the response."""

from __future__ import annotations

import io
import json
import os
import unittest
import urllib.error
from typing import Any
from unittest.mock import patch

from apollo.cli import main

ADDRESS = "Ada@Example.com"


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

        stdout, code = _run(["--url", "http://apollo:8081/", "health"], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {"ok": True})
        self.assertEqual(seen["url"], "http://apollo:8081/healthz")
        self.assertIsNone(seen["authorization"])
        self.assertIsNone(seen["data"])
        self.assertEqual(seen["timeout"], 30)

    def test_create_account_posts_the_email(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["authorization"] = request.get_header("Authorization")
            seen["content_type"] = request.get_header("Content-type")
            seen["body"] = json.loads(request.data.decode())
            return _Response(
                201,
                {"user_id": "5e6f7081-9999-4aaa-8bbb-222233334444", "email": "ada@example.com"},
            )

        stdout, code = _run(["create-account", ADDRESS], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(stdout),
            {"user_id": "5e6f7081-9999-4aaa-8bbb-222233334444", "email": "ada@example.com"},
        )
        self.assertEqual(seen["url"], "http://127.0.0.1:8081/v1/accounts")
        self.assertIsNone(seen["authorization"])
        self.assertEqual(seen["content_type"], "application/json")
        self.assertEqual(seen["body"], {"email": ADDRESS})

    def test_login_posts_the_email_and_prints_the_token_once(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["authorization"] = request.get_header("Authorization")
            seen["body"] = json.loads(request.data.decode())
            return _Response(
                200,
                {
                    "token": "example-session-token",
                    "user_id": "5e6f7081-9999-4aaa-8bbb-222233334444",
                    "user_type": None,
                    "permissions": [],
                    "expires_at": "2026-11-26T06:00:00Z",
                },
            )

        stdout, code = _run(["login", ADDRESS], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["token"], "example-session-token")
        self.assertEqual(seen["url"], "http://127.0.0.1:8081/v1/sessions")
        self.assertIsNone(seen["authorization"])
        self.assertEqual(seen["body"], {"email": ADDRESS})

    def test_session_sends_the_bearer_token_and_does_not_print_it_on_refusal(self) -> None:
        seen: dict[str, Any] = {}

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["authorization"] = request.get_header("Authorization")
            seen["data"] = request.data
            return _Response(200, {"user_id": "user-1", "email": "ada@example.com", "permissions": [], "patient_ids": []})

        stdout, code = _run(["session", "--token", "example-session-token"], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["user_id"], "user-1")
        self.assertNotIn("example-session-token", stdout)
        self.assertEqual(seen["url"], "http://127.0.0.1:8081/v1/sessions/current")
        self.assertEqual(seen["authorization"], "Bearer example-session-token")
        self.assertIsNone(seen["data"])

        def refused(request: Any, timeout: int = 30) -> _Response:
            body = json.dumps(
                {"error": {"code": "session_invalid", "message": "This session is not valid.", "issues": []}}
            ).encode()
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(body))

        stderr, refused_code = _run(["session", "--token", "example-session-token"], opener=refused, stderr=True)
        self.assertEqual(refused_code, 1)
        self.assertIn("session_invalid", stderr)
        self.assertNotIn("example-session-token", stderr)

        missing, missing_code = _run(["session"], opener=opener, stderr=True)
        self.assertEqual(missing_code, 2)
        self.assertEqual(missing, "missing APOLLO_SESSION\n")

    def test_logout_sends_delete_and_prints_nothing(self) -> None:
        seen: dict[str, Any] = {}

        class _Empty:
            def read(self) -> bytes:
                return b""

            def __enter__(self) -> _Empty:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        def opener(request: Any, timeout: int = 30) -> _Empty:
            seen["url"] = request.full_url
            seen["method"] = request.get_method()
            seen["authorization"] = request.get_header("Authorization")
            return _Empty()

        stdout, code = _run(["logout", "--token", "example-session-token"], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "")
        self.assertEqual(seen["url"], "http://127.0.0.1:8081/v1/sessions/current")
        self.assertEqual(seen["method"], "DELETE")
        self.assertEqual(seen["authorization"], "Bearer example-session-token")

    def test_permissions_sends_the_user_id_and_does_not_print_the_token(self) -> None:
        seen: dict[str, Any] = {}
        user_id = "1a2b3c4d-5555-4666-8777-888899990000"

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen["url"] = request.full_url
            seen["authorization"] = request.get_header("Authorization")
            return _Response(200, {"user_id": user_id, "email": "ada@example.com", "permissions": [], "patient_ids": []})

        stdout, code = _run(["permissions", user_id, "--token", "example-session-token"], opener=opener)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["user_id"], user_id)
        self.assertNotIn("example-session-token", stdout)
        self.assertEqual(seen["url"], f"http://127.0.0.1:8081/v1/users/{user_id}/permissions")
        self.assertEqual(seen["authorization"], "Bearer example-session-token")

        missing, missing_code = _run(["permissions", user_id], opener=opener, stderr=True)
        self.assertEqual(missing_code, 2)
        self.assertEqual(missing, "missing APOLLO_SESSION\n")

    def test_disable_and_enable_print_nothing(self) -> None:
        seen: list[dict[str, Any]] = []
        user_id = "5e6f7081-9999-4aaa-8bbb-222233334444"

        class _Empty:
            def read(self) -> bytes:
                return b""

            def __enter__(self) -> _Empty:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        def opener(request: Any, timeout: int = 30) -> _Empty:
            seen.append(
                {
                    "url": request.full_url,
                    "method": request.get_method(),
                    "authorization": request.get_header("Authorization"),
                }
            )
            return _Empty()

        removed, removed_code = _run(["delete-account", user_id, "--token", "example-admin-token"], opener=opener)
        disabled, disabled_code = _run(["disable", user_id, "--token", "example-admin-token"], opener=opener)
        enabled, enabled_code = _run(["enable", user_id, "--token", "example-admin-token"], opener=opener)
        self.assertEqual((removed_code, disabled_code, enabled_code), (0, 0, 0))
        self.assertEqual(removed, "")
        self.assertEqual(disabled, "")
        self.assertEqual(enabled, "")
        self.assertEqual(seen[0]["url"], f"http://127.0.0.1:8081/v1/accounts/{user_id}")
        self.assertEqual(seen[0]["method"], "DELETE")
        self.assertEqual(seen[1]["url"], f"http://127.0.0.1:8081/v1/accounts/{user_id}/disable")
        self.assertEqual(seen[2]["url"], f"http://127.0.0.1:8081/v1/accounts/{user_id}/enable")
        self.assertEqual(seen[1]["method"], "POST")
        self.assertEqual(seen[0]["authorization"], "Bearer example-admin-token")
        self.assertNotIn("example-admin-token", disabled)

    def test_a_refusal_prints_the_error_body_and_not_the_email(self) -> None:
        def opener(request: Any, timeout: int = 30) -> _Response:
            body = json.dumps(
                {
                    "error": {
                        "code": "email_already_registered",
                        "message": "This email is already registered.",
                        "issues": [],
                    }
                }
            ).encode()
            raise urllib.error.HTTPError(request.full_url, 409, "Conflict", {}, io.BytesIO(body))

        stderr, code = _run(["create-account", ADDRESS], opener=opener, stderr=True)
        self.assertEqual(code, 1)
        self.assertIn("email_already_registered", stderr)
        self.assertNotIn(ADDRESS, stderr)
        self.assertNotIn("ada@example.com", stderr)

    def test_an_unreachable_apollo_names_no_address(self) -> None:
        def opener(request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.URLError("connection refused")

        stderr, code = _run(["--url", "http://127.0.0.1:9", "health"], opener=opener, stderr=True)
        self.assertEqual(code, 1)
        parsed = json.loads(stderr)
        self.assertEqual(parsed["error"]["code"], "unavailable")
        self.assertNotIn("127.0.0.1", stderr)


def _run(argv: list[str], *, opener: Any, stderr: bool = False) -> tuple[str, int]:
    stdout_buffer = io.StringIO()
    stderr_buffer = io.StringIO()
    with patch.dict(os.environ, {}, clear=True):
        code = main(argv, opener=opener, stdout=stdout_buffer, stderr=stderr_buffer)
    return (stderr_buffer.getvalue() if stderr else stdout_buffer.getvalue()), code
