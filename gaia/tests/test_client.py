"""The shared Gaia client sends the service it was given."""

from __future__ import annotations

import io
import json
import unittest
import urllib.error
from typing import Any

from gaia.allowlist import APOLLO, MILO
from gaia.auth import APOLLO_TOKEN_ENV, MILO_TOKEN_ENV
from gaia.client import URL_ENV, GaiaClient, GaiaError, client_from_environ

APOLLO_TOKEN = "local-apollo-token"
MILO_TOKEN = "local-milo-token"
SECRET_NOTE = "patient named in the body"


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
    def test_storage_calls_send_the_given_service(self) -> None:
        for service, token in ((APOLLO, APOLLO_TOKEN), (MILO, MILO_TOKEN)):
            with self.subTest(service=service):
                seen: list[tuple[Any, int]] = []

                def opener(request: Any, timeout: int = 30, seen: list[tuple[Any, int]] = seen) -> _Response:
                    seen.append((request, timeout))
                    if request.full_url.endswith("/transactions"):
                        return _Response(200, {"results": [{"count": 1}]})
                    if request.full_url.endswith("/select"):
                        return _Response(200, {"rows": [{"id": "user-1"}]})
                    return _Response(200, {"count": 1})

                client = GaiaClient("http://gaia:8080/", service, token, opener)
                selected = client.select({"table": "users", "columns": ["id"], "limit": 1})
                client.insert({"table": "users", "rows": [{"email": "ada@example.com"}]})
                client.update({"table": "users", "filters": [{"column": "id", "op": "eq", "value": "user-1"}], "set": {"name": "Ada"}})
                client.delete({"table": "patients", "filters": [{"column": "doctor_id", "op": "eq", "value": "user-1"}], "require_count": 1})
                ran = client.transaction([{"op": "delete", "table": "users", "filters": [{"column": "id", "op": "eq", "value": "user-1"}]}])

                self.assertEqual(selected, {"rows": [{"id": "user-1"}]})
                self.assertEqual(ran, {"results": [{"count": 1}]})
                requests = [request for request, _timeout in seen]
                self.assertEqual(
                    [request.full_url for request in requests],
                    [
                        "http://gaia:8080/v1/rows/select",
                        "http://gaia:8080/v1/rows/insert",
                        "http://gaia:8080/v1/rows/update",
                        "http://gaia:8080/v1/rows/delete",
                        "http://gaia:8080/v1/transactions",
                    ],
                )
                for request, timeout in seen:
                    self.assertEqual(request.get_header("Authorization"), f"Bearer {token}")
                    self.assertEqual(request.get_header("X-actor-service"), service)
                    self.assertEqual(timeout, 30)

    def test_health_sends_no_credential(self) -> None:
        seen: list[Any] = []

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen.append(request)
            return _Response(200, {"ok": True})

        body = GaiaClient("http://gaia:8080", MILO, MILO_TOKEN, opener).health()
        self.assertEqual(body, {"ok": True})
        self.assertIsNone(seen[0].data)
        self.assertIsNone(seen[0].get_header("Authorization"))

    def test_a_refusal_keeps_the_status_code_and_constraint(self) -> None:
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
                                "code": "constraint_violation",
                                "message": "The statement violates a constraint.",
                                "issues": [],
                                "constraint": "patients_doctor_id_fkey",
                            }
                        }
                    ).encode()
                ),
            )

        client = GaiaClient("http://gaia:8080", APOLLO, APOLLO_TOKEN, opener)
        with self.assertRaises(GaiaError) as caught:
            client.delete({"table": "users", "filters": [{"column": "id", "op": "eq", "value": "user-1"}], "note": SECRET_NOTE})
        error = caught.exception
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, "constraint_violation")
        self.assertEqual(error.constraint, "patients_doctor_id_fkey")
        self.assertEqual(str(error), "constraint_violation")
        self.assertEqual(error.body()["error"]["constraint"], "patients_doctor_id_fkey")
        self.assertNotIn(APOLLO_TOKEN, str(error))
        self.assertNotIn(SECRET_NOTE, str(error))
        self.assertIsNone(error.__cause__)

    def test_an_unreadable_or_unreachable_gaia_has_no_body(self) -> None:
        def refused(request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.HTTPError(request.full_url, 500, "Error", hdrs=None, fp=io.BytesIO(b"<html>"))

        with self.assertRaises(GaiaError) as caught:
            GaiaClient("http://gaia:8080", MILO, MILO_TOKEN, refused).select({"table": "users", "columns": ["id"], "limit": 1})
        self.assertEqual(caught.exception.status, 500)
        self.assertEqual(caught.exception.code, "internal_error")
        self.assertNotIn("<html>", caught.exception.message)

        def down(_request: Any, timeout: int = 30) -> _Response:
            raise urllib.error.URLError("connection refused")

        with self.assertRaises(GaiaError) as caught:
            GaiaClient("http://gaia:8080", MILO, MILO_TOKEN, down).select({"table": "users", "columns": ["id"], "limit": 1})
        self.assertEqual((caught.exception.status, caught.exception.code), (0, "unavailable"))
        self.assertNotIn(MILO_TOKEN, caught.exception.message)

    def test_an_unknown_service_is_refused_before_a_call(self) -> None:
        with self.assertRaises(ValueError) as caught:
            GaiaClient("http://gaia:8080", "admin", APOLLO_TOKEN)
        self.assertEqual(str(caught.exception), "unknown service admin")


class EnvironTest(unittest.TestCase):
    def test_each_service_reads_its_own_token(self) -> None:
        seen: list[Any] = []

        def opener(request: Any, timeout: int = 30) -> _Response:
            seen.append(request)
            return _Response(200, {"rows": []})

        apollo = client_from_environ(
            APOLLO,
            {URL_ENV: "http://gaia:8080/", APOLLO_TOKEN_ENV: APOLLO_TOKEN},
            opener,
        )
        apollo.select({"table": "users", "columns": ["id"], "limit": 1})
        self.assertEqual(apollo.service, APOLLO)
        self.assertEqual(apollo.base_url, "http://gaia:8080")
        self.assertEqual(seen[0].get_header("Authorization"), f"Bearer {APOLLO_TOKEN}")
        self.assertEqual(seen[0].get_header("X-actor-service"), APOLLO)

        milo = client_from_environ(
            MILO,
            {URL_ENV: "http://gaia:8080/", MILO_TOKEN_ENV: MILO_TOKEN},
        )
        self.assertEqual(milo.service, MILO)
        self.assertEqual(milo.token, MILO_TOKEN)

    def test_a_missing_setting_names_the_variable(self) -> None:
        with self.assertRaises(ValueError) as missing_url:
            client_from_environ(APOLLO, {APOLLO_TOKEN_ENV: APOLLO_TOKEN})
        self.assertEqual(str(missing_url.exception), f"missing {URL_ENV}")
        self.assertNotIn(APOLLO_TOKEN, str(missing_url.exception))
        with self.assertRaises(ValueError) as missing_token:
            client_from_environ(MILO, {URL_ENV: "http://gaia:8080"})
        self.assertEqual(str(missing_token.exception), f"missing {MILO_TOKEN_ENV}")
        with self.assertRaises(ValueError) as missing_apollo:
            client_from_environ(APOLLO, {URL_ENV: "http://gaia:8080"})
        self.assertEqual(str(missing_apollo.exception), f"missing {APOLLO_TOKEN_ENV}")
