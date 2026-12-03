"""The Apollo client calls health and CreateAccount with no bearer token."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from typing import Any

from apollo.client import ApolloClient, ApolloError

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


class ClientTest(unittest.TestCase):
    def test_health_and_create_account_send_no_credential(self) -> None:
        seen: list[tuple[Any, int]] = []

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen.append((request, timeout))
            if request.full_url.endswith("/healthz"):
                return _Response(200, {"ok": True})
            return _Response(
                201,
                {"user_id": "user-1", "name": "Ada Lovelace", "email": "ada@example.com", "user_type": "member"},
            )

        client = ApolloClient("http://apollo:8081/", opener)
        self.assertEqual(client.health(), {"ok": True})
        created = client.create_account("Ada Lovelace", ADDRESS)
        self.assertEqual(created["user_id"], "user-1")
        self.assertEqual(client.base_url, "http://apollo:8081")
        health, create = [request for request, _timeout in seen]
        self.assertEqual(health.full_url, "http://apollo:8081/healthz")
        self.assertIsNone(health.data)
        self.assertIsNone(health.get_header("Authorization"))
        self.assertEqual(create.full_url, "http://apollo:8081/v1/accounts")
        self.assertEqual(json.loads(create.data.decode()), {"name": "Ada Lovelace", "email": ADDRESS})
        self.assertEqual(create.get_header("Content-type"), "application/json")
        self.assertIsNone(create.get_header("Authorization"))
        self.assertEqual([timeout for _request, timeout in seen], [30, 30])

        def officer_opener(request: Any, timeout: int = 30) -> _Response:
            seen.append((request, timeout))
            return _Response(201, {"user_id": "user-2", "name": "Vermont Clinic", "email": "vermont@example.com", "user_type": "officer"})

        officer = ApolloClient("http://apollo:8081", officer_opener).create_account(
            "Vermont Clinic",
            "vermont@example.com",
            "example-admin-token",
            user_type="officer",
            practice_name="Vermont Clinic",
            timezone="America/New_York",
        )
        self.assertEqual(officer["user_type"], "officer")
        posted = seen[-1][0]
        self.assertEqual(
            json.loads(posted.data.decode()),
            {
                "name": "Vermont Clinic",
                "email": "vermont@example.com",
                "user_type": "officer",
                "practice_name": "Vermont Clinic",
                "timezone": "America/New_York",
            },
        )
        self.assertEqual(posted.get_header("Authorization"), "Bearer example-admin-token")

        def login_opener(request: Any, timeout: int = 30) -> _Response:
            seen.append((request, timeout))
            return _Response(200, {"token": "example-session-token", "user_id": "user-1", "permissions": []})

        logged_in = ApolloClient("http://apollo:8081", login_opener).login(ADDRESS)
        self.assertEqual(logged_in["token"], "example-session-token")
        login = seen[-1][0]
        self.assertEqual(login.full_url, "http://apollo:8081/v1/sessions")
        self.assertEqual(json.loads(login.data.decode()), {"email": ADDRESS})
        self.assertIsNone(login.get_header("Authorization"))

        def resolve_opener(request: Any, timeout: int = 30) -> _Response:
            seen.append((request, timeout))
            return _Response(200, {"user_id": "user-1", "email": "ada@example.com", "permissions": [], "patient_ids": []})

        resolved = ApolloClient("http://apollo:8081", resolve_opener).resolve_session("example-session-token")
        self.assertEqual(resolved["user_id"], "user-1")
        resolve = seen[-1][0]
        self.assertEqual(resolve.full_url, "http://apollo:8081/v1/sessions/current")
        self.assertIsNone(resolve.data)
        self.assertEqual(resolve.get_header("Authorization"), "Bearer example-session-token")

    def test_logout_sends_the_bearer_token_and_accepts_an_empty_body(self) -> None:
        seen: list[Any] = []

        class _Empty:
            def read(self) -> bytes:
                return b""

            def __enter__(self) -> _Empty:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        def opener(request: Any, timeout: int = 30) -> _Empty:
            seen.append(request)
            return _Empty()

        result = ApolloClient("http://apollo:8081", opener).logout("example-session-token")
        self.assertIsNone(result)
        self.assertEqual(seen[0].full_url, "http://apollo:8081/v1/sessions/current")
        self.assertEqual(seen[0].get_method(), "DELETE")
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer example-session-token")
        self.assertIsNone(seen[0].data)

    def test_get_permissions_sends_the_bearer_token_and_the_user_id(self) -> None:
        seen: list[Any] = []

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen.append(request)
            return _Response(200, {"user_id": "1a2b3c4d-5555-4666-8777-888899990000", "permissions": []})

        user_id = "1a2b3c4d-5555-4666-8777-888899990000"
        body = ApolloClient("http://apollo:8081", opener).get_permissions("example-session-token", user_id)
        self.assertEqual(body["user_id"], user_id)
        self.assertEqual(seen[0].full_url, f"http://apollo:8081/v1/users/{user_id}/permissions")
        self.assertEqual(seen[0].get_method(), "GET")
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer example-session-token")
        self.assertIsNone(seen[0].data)

    def test_set_permissions_puts_the_type_and_its_links(self) -> None:
        seen: list[Any] = []
        user_id = "1a2b3c4d-5555-4666-8777-888899990000"

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen.append(request)
            return _Response(200, {"user_id": user_id, "user_type": "reviewer", "patient_ids": []})

        body = {"user_type": "reviewer", "patient_ids": []}
        result = ApolloClient("http://apollo:8081", opener).set_permissions("example-session-token", user_id, body)
        self.assertEqual(result["user_type"], "reviewer")
        self.assertEqual(seen[0].get_method(), "PUT")
        self.assertEqual(seen[0].full_url, f"http://apollo:8081/v1/users/{user_id}/permissions")
        self.assertEqual(json.loads(seen[0].data.decode()), body)
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer example-session-token")

    def test_disable_and_enable_post_with_the_bearer_token_and_an_empty_body(self) -> None:
        seen: list[Any] = []

        class _Empty:
            def read(self) -> bytes:
                return b""

            def __enter__(self) -> _Empty:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        def opener(request: Any, timeout: int = 30) -> _Empty:
            seen.append(request)
            return _Empty()

        user_id = "5e6f7081-9999-4aaa-8bbb-222233334444"
        client = ApolloClient("http://apollo:8081", opener)
        self.assertIsNone(client.delete_account("example-admin-token", user_id))
        self.assertIsNone(client.disable_account("example-admin-token", user_id))
        self.assertIsNone(client.enable_account("example-admin-token", user_id))
        self.assertEqual(seen[0].full_url, f"http://apollo:8081/v1/accounts/{user_id}")
        self.assertEqual(seen[1].full_url, f"http://apollo:8081/v1/accounts/{user_id}/disable")
        self.assertEqual(seen[2].full_url, f"http://apollo:8081/v1/accounts/{user_id}/enable")
        self.assertEqual([request.get_method() for request in seen], ["DELETE", "POST", "POST"])
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer example-admin-token")
        self.assertIsNone(seen[0].data)

    def test_update_and_coverage_send_the_account_and_the_bearer_token(self) -> None:
        seen: list[Any] = []
        user_id = "5e6f7081-9999-4aaa-8bbb-222233334444"

        class _Empty:
            def read(self) -> bytes:
                return b""

            def __enter__(self) -> _Empty:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        def opener(request: Any, timeout: int = 30) -> _Response | _Empty:
            seen.append(request)
            if request.get_method() == "DELETE":
                return _Empty()
            if request.get_method() == "PATCH":
                return _Response(200, {"user_id": user_id, "name": "Ada Byron", "email": "ada@example.com"})
            return _Response(200, {"patient_id": user_id, "health_plan_id": "OXB-1005"})

        client = ApolloClient("http://apollo:8081", opener)
        updated = client.update_account("example-session-token", user_id, name="Ada Byron", email=ADDRESS)
        covered = client.set_coverage(
            "example-session-token",
            user_id,
            {
                "health_plan_name": "Oxbridge PPO",
                "health_plan_id": "OXB-1005",
                "coverage_start": "2026-01-01",
                "coverage_end": "2028-12-31",
            },
        )
        coverage_id = "a11ce000-1111-4222-8333-444455556601"
        self.assertIsNone(client.delete_coverage("example-session-token", user_id, coverage_id))
        self.assertEqual(updated["name"], "Ada Byron")
        self.assertEqual(covered["health_plan_id"], "OXB-1005")
        self.assertEqual(seen[0].get_method(), "PATCH")
        self.assertEqual(json.loads(seen[0].data.decode()), {"name": "Ada Byron", "email": ADDRESS})
        self.assertEqual(seen[1].get_method(), "PUT")
        self.assertEqual(seen[1].full_url, f"http://apollo:8081/v1/accounts/{user_id}/coverage")
        self.assertEqual(seen[2].get_method(), "DELETE")
        self.assertEqual(
            seen[2].full_url,
            f"http://apollo:8081/v1/accounts/{user_id}/coverage/{coverage_id}",
        )
        self.assertIsNone(seen[2].data)
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer example-session-token")

    def test_a_refusal_keeps_the_status_and_code(self) -> None:
        def opener(request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.HTTPError(
                request.full_url,
                409,
                "Conflict",
                hdrs=None,
                fp=io.BytesIO(
                    json.dumps(
                        {
                            "error": {
                                "code": "email_already_registered",
                                "message": "This email is already registered.",
                                "issues": [],
                            }
                        }
                    ).encode()
                ),
            )

        with self.assertRaises(ApolloError) as caught:
            ApolloClient("http://apollo:8081", opener).create_account("Ada Lovelace", ADDRESS)
        error = caught.exception
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, "email_already_registered")
        self.assertEqual(str(error), "email_already_registered")
        self.assertEqual(
            error.body(),
            {"error": {"code": "email_already_registered", "message": "This email is already registered.", "issues": []}},
        )
        self.assertNotIn(ADDRESS, str(error))
        self.assertNotIn(ADDRESS, error.message)
        self.assertIsNone(error.__cause__)

    def test_an_unreadable_or_unreachable_apollo_hides_the_body(self) -> None:
        def refused(request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.HTTPError(request.full_url, 500, "Error", hdrs=None, fp=io.BytesIO(b"<html>secret"))

        with self.assertRaises(ApolloError) as caught:
            ApolloClient("http://apollo:8081", refused).health()
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(caught.exception.code, "internal_error")
        self.assertNotIn("<html>", caught.exception.message)
        self.assertNotIn("secret", caught.exception.message)

        def down(_request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.URLError("connection refused")

        with self.assertRaises(ApolloError) as caught:
            ApolloClient("http://apollo:8081", down).create_account("Ada Lovelace", ADDRESS)
        self.assertEqual((caught.exception.status, caught.exception.code), (0, "unavailable"))
        self.assertNotIn(ADDRESS, caught.exception.message)
        self.assertIsNone(caught.exception.__cause__)
