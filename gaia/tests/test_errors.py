"""Failures become the shared error body, without row contents."""

import json
import unittest

import psycopg

from gaia.allowlist import AllowlistError
from gaia.auth import AuthenticationError
from gaia.errors import error_response
from gaia.sql import QueryError
from gaia.tx import DatabaseRefusal, RowCountMismatch


class ErrorResponseTest(unittest.TestCase):
    def test_a_bad_body_or_a_refused_name_is_gaia_rejected(self) -> None:
        malformed = error_response(json.JSONDecodeError("SECRET-NOTE", "doc", 0))
        self.assertEqual(malformed.status, 400)
        self.assertEqual(
            malformed.body,
            {
                "error": {
                    "code": "gaia_rejected",
                    "message": "The request body is not valid JSON.",
                    "issues": [],
                }
            },
        )
        self.assertNotIn("SECRET-NOTE", json.dumps(malformed.body))

        hidden = error_response(AllowlistError("milo cannot use column users.token_hash"))
        unknown = error_response(AllowlistError("milo cannot use column users.not_a_column"))
        self.assertEqual(hidden.body, unknown.body)
        self.assertEqual(hidden.body["error"]["message"], "Unknown table or column.")
        self.assertNotIn("token_hash", json.dumps(hidden.body))
        duplicate = error_response(AllowlistError("duplicate column"))
        self.assertEqual(duplicate.body["error"]["message"], "duplicate column")

        shape = error_response(QueryError("a primary key cannot be updated"))
        self.assertEqual(shape.status, 400)
        self.assertEqual(shape.body["error"]["code"], "gaia_rejected")
        self.assertEqual(shape.body["error"]["message"], "a primary key cannot be updated")

        cast = error_response(DatabaseRefusal(sqlstate="22P02", constraint=None))
        self.assertEqual(cast.status, 400)
        self.assertEqual(cast.body["error"]["message"], "A value has the wrong type or shape.")
        self.assertNotIn("constraint", cast.body["error"])

    def test_a_bad_credential_does_not_repeat_the_token(self) -> None:
        response = error_response(AuthenticationError("bearer secret-token-value"))
        self.assertEqual(response.status, 401)
        self.assertEqual(
            response.body,
            {
                "error": {
                    "code": "service_credential_rejected",
                    "message": "The service credential is missing or does not match.",
                    "issues": [],
                }
            },
        )
        self.assertNotIn("secret-token-value", json.dumps(response.body))

    def test_a_constraint_failure_names_the_constraint_and_not_the_row(self) -> None:
        response = error_response(
            DatabaseRefusal(sqlstate="23514", constraint="request_workflows_steps_append_only")
        )
        self.assertEqual(response.status, 409)
        self.assertEqual(
            response.body,
            {
                "error": {
                    "code": "constraint_violation",
                    "message": "The statement violates a constraint.",
                    "issues": [],
                    "constraint": "request_workflows_steps_append_only",
                }
            },
        )

        unique = psycopg.errors.UniqueViolation("duplicate key SECRET-NOTE-xyz")
        leaked = error_response(unique)
        self.assertEqual(leaked.status, 409)
        self.assertEqual(leaked.body["error"]["code"], "constraint_violation")
        self.assertIsNone(leaked.body["error"]["constraint"])
        self.assertNotIn("SECRET-NOTE-xyz", json.dumps(leaked.body))

        foreign_key = error_response(DatabaseRefusal(sqlstate="23503", constraint="requests_patient_id_fkey"))
        self.assertEqual(foreign_key.body["error"]["constraint"], "requests_patient_id_fkey")

    def test_a_row_count_mismatch_has_no_constraint_and_no_counts(self) -> None:
        response = error_response(RowCountMismatch(1, 0))
        self.assertEqual(response.status, 409)
        self.assertEqual(
            response.body,
            {
                "error": {
                    "code": "row_count_mismatch",
                    "message": "The number of updated rows did not match require_count.",
                    "issues": [],
                }
            },
        )
        self.assertNotIn("constraint", response.body["error"])

    def test_an_unexpected_failure_hides_its_text(self) -> None:
        response = error_response(RuntimeError("Alex Rivera"))
        self.assertEqual(response.status, 500)
        self.assertEqual(
            response.body,
            {
                "error": {
                    "code": "internal_error",
                    "message": "The request could not be completed.",
                    "issues": [],
                }
            },
        )
        self.assertNotIn("Alex Rivera", json.dumps(response.body))
        denied = error_response(DatabaseRefusal(sqlstate="42501", constraint=None))
        self.assertEqual(denied.body, response.body)


if __name__ == "__main__":
    unittest.main()
