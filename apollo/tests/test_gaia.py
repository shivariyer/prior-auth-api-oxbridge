"""Apollo against a real Gaia and the schema.

The examples in the Apollo section of docs/API.md run here, and so does every
refusal those routes document. Postgres is a throwaway container. Gaia and
Apollo are the real WSGI apps.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import unittest
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from apollo.http import App as ApolloApp
from apollo.http import bind as bind_apollo
from gaia.auth import ServiceCredentials
from gaia.client import GaiaClient
from gaia.http import App as GaiaApp
from gaia.http import bind as bind_gaia
from gaia.tests.test_tx import _psql, _published_port, _wait_until_ready

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
EXPIRES = "2026-11-26T06:00:00Z"
ADMIN = "4d5e6f70-8888-4999-8aaa-111122223333"
ALEX = "6b9f1c2a-1111-4222-8333-444455556666"
BLAKE = "7c0e2d3b-2222-4333-8444-555566667777"
CASEY = "8d1f3e4c-3333-4444-8555-666677778888"
CASEY_PLAN = "a11ce003-3333-4444-8555-666677778803"
MAINE = "1a2b3c4d-5555-4666-8777-888899990000"
UNKNOWN = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
OFFICER_PERMISSIONS = [
    "submit_request",
    "edit_request",
    "withdraw_request",
    "resubmit_request",
    "view_practice_requests",
    "view_clinical_note",
]
MAINE_PATIENTS = [ALEX, BLAKE]
IN_USE = (
    "This account is referenced by an active or decided request as patient or requester, "
    "is assigned to a pending request, its patient list is not empty, "
    "or its id is on an officer or reviewer list."
)
_PENDING = [{"line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": None}]
_APPROVED = [{"line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "approved", "denial_reason": None}]


class ApolloGaiaTest(unittest.TestCase):
    container: str
    base: str
    owner: psycopg.Connection
    _seq = 0

    @classmethod
    def setUpClass(cls) -> None:
        cls.container = f"prior-auth-apollo-gaia-{os.getpid()}"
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
        _psql(cls.container, (ROOT / "db" / "migrations" / "001_schema.sql").read_text())
        _psql(cls.container, (ROOT / "db" / "docker" / "002_gaia_role.sql").read_text())
        _psql(cls.container, (ROOT / "db" / "seed" / "sample.sql").read_text())
        port = _published_port(cls.container)
        credentials = ServiceCredentials(apollo="apollo-service-token", milo="milo-service-token")

        def connect() -> psycopg.Connection:
            return psycopg.connect(host="127.0.0.1", port=port, user="gaia", dbname="prior_auth")

        cls.gaia_server = bind_gaia(GaiaApp(credentials, connect), "127.0.0.1", 0)
        gaia_base = f"http://127.0.0.1:{cls.gaia_server.server_address[1]}"
        cls.gaia_thread = threading.Thread(target=cls.gaia_server.serve_forever, daemon=True)
        cls.gaia_thread.start()
        apollo = ApolloApp(
            GaiaClient(gaia_base, "apollo", "apollo-service-token"),
            clock=lambda: NOW,
        )
        cls.apollo_server = bind_apollo(apollo, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.apollo_server.server_address[1]}"
        cls.apollo_thread = threading.Thread(target=cls.apollo_server.serve_forever, daemon=True)
        cls.apollo_thread.start()
        cls.owner = psycopg.connect(host="127.0.0.1", port=port, user="postgres", dbname="prior_auth", autocommit=True)
        cls.addClassCleanup(cls.owner.close)

    @classmethod
    def _stop(cls) -> None:
        for name in ("apollo_server", "gaia_server"):
            server = getattr(cls, name, None)
            if server is not None:
                server.shutdown()
                server.server_close()
        for name in ("apollo_thread", "gaia_thread"):
            thread = getattr(cls, name, None)
            if thread is not None:
                thread.join(5)
        if getattr(cls, "container", None):
            subprocess.run(["docker", "rm", "-f", cls.container], capture_output=True, check=False)

    def test_health_is_up(self) -> None:
        status, body = self._call("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True})

    def test_the_documented_account_examples(self) -> None:
        created, created_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": " Ada Lovelace ", "email": " Ada@Example.com "},
        )
        self.assertEqual(created, 201)
        user_id = created_body["user_id"]
        self.assertEqual(created_body["name"], "Ada Lovelace")
        self.assertEqual(created_body["email"], "ada@example.com")
        self.assertEqual(created_body["user_type"], "member")
        self.assertEqual(self._plans(user_id), 0)

        logged_in, session = self._call("POST", "/v1/sessions", {"email": "ada@example.com"})
        self.assertEqual(logged_in, 200)
        token = session["token"]
        self.assertEqual(session["user_id"], user_id)
        self.assertEqual(session["user_type"], "member")
        self.assertEqual(session["permissions"], ["view_own_requests"])
        self.assertEqual(session["expires_at"], EXPIRES)
        self.assertNotIn(token, json.dumps({key: value for key, value in session.items() if key != "token"}))

        resolved, profile = self._call("GET", "/v1/sessions/current", token=token)
        self.assertEqual(resolved, 200)
        self.assertEqual(profile["user_id"], user_id)
        self.assertEqual(profile["name"], "Ada Lovelace")
        self.assertEqual(profile["email"], "ada@example.com")
        self.assertEqual(profile["user_type"], "member")
        self.assertEqual(profile["permissions"], ["view_own_requests"])
        self.assertIsNone(profile["practice_name"])
        self.assertIsNone(profile["timezone"])
        self.assertEqual(profile["patient_ids"], [])
        self.assertNotIn("token", profile)

        renamed, renamed_body = self._call("PATCH", f"/v1/accounts/{user_id}", {"name": "Ada Byron"}, token=token)
        self.assertEqual(renamed, 200)
        self.assertEqual(renamed_body, {"user_id": user_id, "name": "Ada Byron", "email": "ada@example.com"})

        untouched, untouched_body = self._call("PATCH", f"/v1/accounts/{user_id}", {}, token=token)
        self.assertEqual(untouched, 200)
        self.assertEqual(untouched_body["name"], "Ada Byron")
        same_email, same_email_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}",
            {"email": " Ada@Example.com "},
            token=token,
        )
        self.assertEqual(same_email, 200)
        self.assertEqual(same_email_body["email"], "ada@example.com")

        admin = self._token("admin@example.com")
        reviewer, reviewer_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Reviewer Example", "email": self._email(), "user_type": "reviewer"},
            token=admin,
        )
        self.assertEqual(reviewer, 201)
        self.assertEqual(reviewer_body["user_type"], "reviewer")

        signed_out, empty = self._call("DELETE", "/v1/sessions/current", token=token)
        self.assertEqual(signed_out, 204)
        self.assertIsNone(empty)
        again, again_body = self._call("GET", "/v1/sessions/current", token=token)
        self._assert_error(again, again_body, 401, "session_invalid")

        removed, removed_body = self._call("DELETE", f"/v1/accounts/{user_id}", token=admin)
        self.assertEqual(removed, 204)
        self.assertIsNone(removed_body)
        missing, missing_body = self._call("POST", "/v1/sessions", {"email": "ada@example.com"})
        self._assert_error(missing, missing_body, 401, "unknown_email")

    def test_the_documented_coverage_examples(self) -> None:
        admin = self._token("admin@example.com")
        user_id = self._member(admin)
        token = self._token(self._address(user_id))
        first, first_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            {
                "health_plan_name": "Oxbridge PPO",
                "health_plan_id": self._plan_id(),
                "coverage_start": "2026-01-01",
                "coverage_end": "2028-12-31",
                "coverage_rules": "Office visits and imaging require prior authorization.",
                "is_primary": True,
            },
            token=token,
        )
        self.assertEqual(first, 201)
        coverage_id = first_body["coverage_id"]
        self.assertEqual(first_body["patient_id"], user_id)
        self.assertEqual(first_body["health_plan_name"], "Oxbridge PPO")
        self.assertEqual(first_body["coverage_start"], "2026-01-01")
        self.assertEqual(first_body["coverage_end"], "2028-12-31")
        self.assertEqual(first_body["coverage_rules"], "Office visits and imaging require prior authorization.")
        self.assertTrue(first_body["is_primary"])

        replaced, replaced_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            {
                "health_plan_name": "Oxbridge PPO Plus",
                "health_plan_id": first_body["health_plan_id"],
                "coverage_start": "2026-01-01",
                "coverage_end": "2028-12-31",
            },
            token=token,
        )
        self.assertEqual(replaced, 200)
        self.assertEqual(replaced_body["coverage_id"], coverage_id)
        self.assertEqual(replaced_body["health_plan_name"], "Oxbridge PPO Plus")
        self.assertIsNone(replaced_body["coverage_rules"])
        self.assertTrue(replaced_body["is_primary"])

        second_id = self._plan_id()
        second, second_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            self._plan(second_id, is_primary=False),
            token=token,
        )
        self.assertEqual(second, 201)
        self.assertFalse(second_body["is_primary"])
        self.assertTrue(self._is_primary(coverage_id))

        switched, switched_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{second_body['coverage_id']}",
            {"is_primary": True},
            token=token,
        )
        self.assertEqual(switched, 200)
        self.assertEqual(switched_body["coverage_id"], second_body["coverage_id"])
        self.assertTrue(switched_body["is_primary"])
        self.assertFalse(self._is_primary(coverage_id))

        stored, stored_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{coverage_id}",
            {},
            token=token,
        )
        self.assertEqual(stored, 200)
        self.assertEqual(stored_body["health_plan_name"], "Oxbridge PPO Plus")
        self.assertFalse(stored_body["is_primary"])

        cleared, cleared_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{second_body['coverage_id']}",
            {"coverage_rules": None},
            token=token,
        )
        self.assertEqual(cleared, 200)
        self.assertIsNone(cleared_body["coverage_rules"])

        removed, removed_body = self._call(
            "DELETE",
            f"/v1/accounts/{user_id}/coverage/{coverage_id}",
            token=token,
        )
        self.assertEqual(removed, 204)
        self.assertIsNone(removed_body)
        self.assertTrue(self._is_primary(second_body["coverage_id"]))
        self.assertEqual(self._plans(user_id), 1)

    def test_the_documented_permission_examples(self) -> None:
        admin = self._token("admin@example.com")
        status, body = self._call("GET", f"/v1/users/{MAINE}/permissions", token=admin)
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "user_id": MAINE,
                "name": "Maine Orthopedics",
                "email": "office-maine@example.com",
                "user_type": "officer",
                "permissions": OFFICER_PERMISSIONS,
                "practice_name": "Maine Orthopedics",
                "timezone": "America/New_York",
                "patient_ids": MAINE_PATIENTS,
            },
        )

        officer = self._token("office-maine@example.com")
        resolved, profile = self._call("GET", "/v1/sessions/current", token=officer)
        self.assertEqual(resolved, 200)
        self.assertEqual(profile["user_id"], MAINE)
        self.assertEqual(profile["permissions"], OFFICER_PERMISSIONS)
        self.assertEqual(profile["patient_ids"], MAINE_PATIENTS)
        self.assertNotIn("token", profile)

        replaced, replaced_body = self._call(
            "PUT",
            f"/v1/users/{MAINE}/permissions",
            {
                "user_type": "officer",
                "practice_name": "Maine Orthopedics",
                "timezone": "America/New_York",
                "patient_ids": MAINE_PATIENTS,
            },
            token=admin,
        )
        self.assertEqual(replaced, 200)
        self.assertEqual(replaced_body["user_type"], "officer")
        self.assertEqual(replaced_body["permissions"], OFFICER_PERMISSIONS)
        self.assertEqual(replaced_body["patient_ids"], MAINE_PATIENTS)

        listed = self._member(admin)
        reviewer = self._member(admin)
        granted, granted_body = self._call(
            "PUT",
            f"/v1/users/{reviewer}/permissions",
            {"user_type": "reviewer", "patient_ids": [listed]},
            token=admin,
        )
        self.assertEqual(granted, 200)
        self.assertEqual(granted_body["user_type"], "reviewer")
        self.assertEqual(granted_body["permissions"], [
            "view_queue",
            "pick_up_request",
            "decide_request",
            "view_assigned",
            "view_clinical_note",
            "view_denial_reason",
        ])
        self.assertEqual(granted_body["patient_ids"], [listed])
        self.assertEqual(self._plans(listed), 0)

    def test_create_account_refusals(self) -> None:
        admin = self._token("admin@example.com")
        officer = self._token("office-maine@example.com")
        blank, blank_body = self._call("POST", "/v1/accounts", {"name": " ", "email": self._email()})
        self._assert_error(blank, blank_body, 400, "invalid_name")
        malformed, malformed_body = self._call("POST", "/v1/accounts", {"name": "Ada", "email": "not-an-email"})
        self._assert_error(malformed, malformed_body, 400, "invalid_email")
        broken, broken_body = self._call("POST", "/v1/accounts", raw=b"{")
        self._assert_error(broken, broken_body, 400, "invalid_email")
        extra, extra_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": self._email(), "user_type": "member"},
        )
        self._assert_error(extra, extra_body, 400, "invalid_account", absent=("member",))
        unknown, unknown_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": self._email(), "user_type": "auditor"},
            token=admin,
        )
        self._assert_error(unknown, unknown_body, 400, "invalid_user_type", absent=("auditor",))
        empty_type, empty_type_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": self._email(), "user_type": " "},
            token=admin,
        )
        self._assert_error(empty_type, empty_type_body, 400, "invalid_user_type")
        practice, practice_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": self._email(), "user_type": "officer", "timezone": "America/New_York"},
            token=admin,
        )
        self._assert_error(practice, practice_body, 400, "invalid_practice")
        zone, zone_body = self._call(
            "POST",
            "/v1/accounts",
            {
                "name": "Ada",
                "email": self._email(),
                "user_type": "officer",
                "practice_name": "North Clinic",
                "timezone": "Not/AZone",
            },
            token=admin,
        )
        self._assert_error(zone, zone_body, 400, "invalid_timezone", absent=("Not/AZone",))
        linked, linked_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": self._email(), "user_type": "member", "practice_name": "North Clinic"},
            token=admin,
        )
        self._assert_error(linked, linked_body, 400, "invalid_account")
        unused = self._email()
        denied, denied_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": unused},
            token=officer,
        )
        self._assert_error(denied, denied_body, 403, "permission_denied", absent=(unused,))
        absent, absent_body = self._call("POST", "/v1/sessions", {"email": unused})
        self._assert_error(absent, absent_body, 401, "unknown_email")
        stale, stale_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": self._email()},
            token="not-a-session",
        )
        self._assert_error(stale, stale_body, 401, "session_invalid", absent=("not-a-session",))

        taken = self._email()
        self._call("POST", "/v1/accounts", {"name": "Ada", "email": f" {taken.upper()} "})
        duplicate, duplicate_body = self._call("POST", "/v1/accounts", {"name": "Ada", "email": taken})
        self._assert_error(duplicate, duplicate_body, 409, "email_already_registered", absent=(taken,))

        other = self._member(admin)
        self._call("PUT", f"/v1/users/{other}/permissions", {"user_type": "admin"}, token=admin)
        other_token = self._token(self._address(other))
        self._call("POST", f"/v1/accounts/{other}/disable", token=admin)
        blocked, blocked_body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Ada", "email": self._email()},
            token=other_token,
        )
        self._assert_error(blocked, blocked_body, 403, "account_disabled")

    def test_update_account_refusals(self) -> None:
        admin = self._token("admin@example.com")
        user_id = self._member(admin)
        token = self._token(self._address(user_id))
        other = self._member(admin)
        officer = self._token("office-maine@example.com")
        blank, blank_body = self._call("PATCH", f"/v1/accounts/{user_id}", {"name": " "}, token=token)
        self._assert_error(blank, blank_body, 400, "invalid_name")
        bad_email, bad_email_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}",
            {"email": "not-an-email"},
            token=token,
        )
        self._assert_error(bad_email, bad_email_body, 400, "invalid_email")
        extra, extra_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}",
            {"name": "Ada", "user_type": "admin"},
            token=token,
        )
        self._assert_error(extra, extra_body, 400, "invalid_account", absent=("admin",))
        stranger, stranger_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}",
            {"name": "Changed"},
            token=officer,
        )
        self._assert_error(stranger, stranger_body, 403, "permission_denied")
        self.assertEqual(self._name(user_id), "Listed Member")
        missing, missing_body = self._call("PATCH", f"/v1/accounts/{user_id}", {"name": "Ada"})
        self._assert_error(missing, missing_body, 401, "session_invalid")
        unknown, unknown_body = self._call("PATCH", f"/v1/accounts/{UNKNOWN}", {"name": "Ada"}, token=admin)
        self._assert_error(unknown, unknown_body, 404, "unknown_user", absent=(UNKNOWN,))
        shape, shape_body = self._call("PATCH", "/v1/accounts/not-a-uuid", {"name": "Ada"}, token=admin)
        self._assert_error(shape, shape_body, 404, "not_found")
        taken, taken_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}",
            {"email": self._address(other)},
            token=token,
        )
        self._assert_error(taken, taken_body, 409, "email_already_registered")
        self._call("POST", f"/v1/accounts/{user_id}/disable", token=admin)
        disabled, disabled_body = self._call("PATCH", f"/v1/accounts/{user_id}", {"name": "Ada"}, token=token)
        self._assert_error(disabled, disabled_body, 403, "account_disabled")

    def test_delete_account_refusals_keep_coverage(self) -> None:
        admin = self._token("admin@example.com")
        officer = self._token("office-maine@example.com")
        denied, denied_body = self._call("DELETE", f"/v1/accounts/{ALEX}", token=officer)
        self._assert_error(denied, denied_body, 403, "permission_denied")
        missing, missing_body = self._call("DELETE", f"/v1/accounts/{ALEX}")
        self._assert_error(missing, missing_body, 401, "session_invalid")
        unknown, unknown_body = self._call("DELETE", f"/v1/accounts/{UNKNOWN}", token=admin)
        self._assert_error(unknown, unknown_body, 404, "unknown_user", absent=(UNKNOWN,))
        shape, shape_body = self._call("DELETE", "/v1/accounts/not-a-uuid", token=admin)
        self._assert_error(shape, shape_body, 404, "not_found")

        listed, listed_body = self._call("DELETE", f"/v1/accounts/{ALEX}", token=admin)
        self._assert_error(listed, listed_body, 409, "account_in_use")
        self.assertEqual(listed_body["error"]["message"], IN_USE)
        self.assertEqual(self._plans(ALEX), 1)
        busy, busy_body = self._call("DELETE", f"/v1/accounts/{MAINE}", token=admin)
        self._assert_error(busy, busy_body, 409, "account_in_use")
        self.assertEqual(self._user_type(MAINE), "officer")

        patient = self._member(admin)
        plan = self._plan_id()
        self._call("PUT", f"/v1/accounts/{patient}/coverage", self._plan(plan), token=admin)
        keeper = self._reviewer(admin)
        self._call(
            "PUT",
            f"/v1/users/{keeper}/permissions",
            {"user_type": "reviewer", "patient_ids": [patient]},
            token=admin,
        )
        self._pending(patient_id=patient, requester_id=MAINE, coverage_id=self._coverage_id(plan))
        named, named_body = self._call("DELETE", f"/v1/accounts/{patient}", token=admin)
        self._assert_error(named, named_body, 409, "account_in_use")
        self.assertEqual(self._plans(patient), 1)
        coverage_id = self._coverage_id(plan)
        blocked_cov, blocked_cov_body = self._call(
            "DELETE",
            f"/v1/accounts/{patient}/coverage/{coverage_id}",
            token=admin,
        )
        self._assert_error(blocked_cov, blocked_cov_body, 409, "coverage_in_use")
        narrowed_cov, narrowed_cov_body = self._call(
            "PATCH",
            f"/v1/accounts/{patient}/coverage/{coverage_id}",
            {"coverage_end": "2026-11-01"},
            token=admin,
        )
        self._assert_error(narrowed_cov, narrowed_cov_body, 409, "coverage_in_use")
        self.assertEqual(self._plans(patient), 1)
        self.assertEqual(self._requests(patient), 1)
        self.assertEqual(self._patients(keeper), [patient])

        requester = self._officer(admin)
        self._pending(patient_id=ALEX, requester_id=requester)
        filed, filed_body = self._call("DELETE", f"/v1/accounts/{requester}", token=admin)
        self._assert_error(filed, filed_body, 409, "account_in_use")
        self.assertEqual(self._user_type(requester), "officer")

        reviewer = self._reviewer(admin)
        self._decided(patient_id=ALEX, requester_id=MAINE, reviewer_id=reviewer)
        decided_del, decided_del_body = self._call("DELETE", f"/v1/accounts/{reviewer}", token=admin)
        self.assertEqual(decided_del, 204)
        self.assertIsNone(decided_del_body)

        holder = self._reviewer(admin)
        self._pending(patient_id=ALEX, requester_id=MAINE, assigned_to=holder)
        held, held_body = self._call("DELETE", f"/v1/accounts/{holder}", token=admin)
        self._assert_error(held, held_body, 409, "account_in_use")

        withdrawn_member = self._member(admin)
        withdrawn_plan = self._plan_id()
        self._call("PUT", f"/v1/accounts/{withdrawn_member}/coverage", self._plan(withdrawn_plan), token=admin)
        withdrawn_cov_id = self._coverage_id(withdrawn_plan)
        self._withdrawn(patient_id=withdrawn_member, requester_id=MAINE, coverage_id=withdrawn_cov_id)
        del_cov_status, _ = self._call(
            "DELETE",
            f"/v1/accounts/{withdrawn_member}/coverage/{withdrawn_cov_id}",
            token=admin,
        )
        self.assertEqual(del_cov_status, 204)
        del_mem_status, _ = self._call("DELETE", f"/v1/accounts/{withdrawn_member}", token=admin)
        self.assertEqual(del_mem_status, 204)

        covered = self._member(admin)
        self._call("PUT", f"/v1/accounts/{covered}/coverage", self._plan(self._plan_id()), token=admin)
        removed, removed_body = self._call("DELETE", f"/v1/accounts/{covered}", token=admin)
        self.assertEqual(removed, 204)
        self.assertIsNone(removed_body)
        self.assertEqual(self._plans(covered), 0)
        self.assertIsNone(self._user_type(covered))

        empty = self._officer(admin)
        self._call("DELETE", f"/v1/accounts/{empty}", token=admin)
        self.assertIsNone(self._user_type(empty))

    def test_coverage_refusals(self) -> None:
        admin = self._token("admin@example.com")
        user_id = self._member(admin)
        token = self._token(self._address(user_id))
        officer = self._token("office-maine@example.com")
        plan = self._plan_id()
        created, created_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            self._plan(plan, is_primary=False),
            token=token,
        )
        self.assertEqual(created, 201)
        self.assertTrue(created_body["is_primary"])
        coverage_id = created_body["coverage_id"]

        incomplete, incomplete_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            {"health_plan_name": "Oxbridge PPO"},
            token=token,
        )
        self._assert_error(incomplete, incomplete_body, 400, "invalid_coverage")
        backwards, backwards_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            self._plan(self._plan_id(), coverage_start="2026-12-31", coverage_end="2026-01-01"),
            token=token,
        )
        self._assert_error(backwards, backwards_body, 400, "invalid_coverage")
        blank, blank_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            self._plan(self._plan_id(), coverage_rules=" "),
            token=token,
        )
        self._assert_error(blank, blank_body, 400, "invalid_coverage")
        holder = self._member(admin)
        stolen = self._plan_id()
        self._call("PUT", f"/v1/accounts/{holder}/coverage", self._plan(stolen), token=admin)
        taken, taken_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            self._plan(stolen),
            token=token,
        )
        self._assert_error(taken, taken_body, 409, "plan_id_already_registered", absent=(stolen,))
        stranger, stranger_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            self._plan(self._plan_id()),
            token=officer,
        )
        self._assert_error(stranger, stranger_body, 403, "permission_denied")
        own, own_body = self._call(
            "PUT",
            f"/v1/accounts/{MAINE}/coverage",
            self._plan(self._plan_id()),
            token=officer,
        )
        self._assert_error(own, own_body, 403, "permission_denied")
        unknown, unknown_body = self._call(
            "PUT",
            f"/v1/accounts/{UNKNOWN}/coverage",
            self._plan(self._plan_id()),
            token=admin,
        )
        self._assert_error(unknown, unknown_body, 404, "unknown_user", absent=(UNKNOWN,))
        member, member_body = self._call(
            "PUT",
            f"/v1/accounts/{MAINE}/coverage",
            self._plan(self._plan_id()),
            token=admin,
        )
        self._assert_error(member, member_body, 409, "coverage_member")
        stale, stale_body = self._call("PUT", f"/v1/accounts/{user_id}/coverage", self._plan(self._plan_id()))
        self._assert_error(stale, stale_body, 401, "session_invalid")

        other = self._plan_id()
        added, added_body = self._call(
            "PUT",
            f"/v1/accounts/{user_id}/coverage",
            self._plan(other, coverage_end="2026-11-24"),
            token=token,
        )
        self.assertEqual(added, 201)
        ended, ended_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{added_body['coverage_id']}",
            {"is_primary": True},
            token=token,
        )
        self._assert_error(ended, ended_body, 409, "coverage_ended")
        self.assertEqual(ended_body["error"]["message"], "Choose a plan that has not ended.")
        self.assertTrue(self._is_primary(coverage_id))
        extended, extended_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{added_body['coverage_id']}",
            {"is_primary": True, "coverage_end": "2026-11-25"},
            token=token,
        )
        self.assertEqual(extended, 200)
        self.assertTrue(extended_body["is_primary"])
        demote, demote_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{added_body['coverage_id']}",
            {"is_primary": False},
            token=token,
        )
        self._assert_error(demote, demote_body, 409, "primary_coverage")
        self.assertEqual(demote_body["error"]["message"], "Choose another primary plan first.")
        kept, kept_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{coverage_id}",
            {"health_plan_id": plan},
            token=token,
        )
        self.assertEqual(kept, 200)
        self.assertEqual(kept_body["health_plan_id"], plan)
        clash, clash_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{coverage_id}",
            {"health_plan_id": other},
            token=token,
        )
        self._assert_error(clash, clash_body, 409, "plan_id_already_registered", absent=(other,))
        absent, absent_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{UNKNOWN}",
            {"health_plan_name": "Other"},
            token=token,
        )
        self._assert_error(absent, absent_body, 404, "coverage_not_found", absent=(UNKNOWN,))
        wrong, wrong_body = self._call(
            "PATCH",
            f"/v1/accounts/{MAINE}/coverage/{coverage_id}",
            {"health_plan_name": "Other"},
            token=admin,
        )
        self._assert_error(wrong, wrong_body, 409, "coverage_member")
        blocked, blocked_body = self._call(
            "DELETE",
            f"/v1/accounts/{user_id}/coverage/{added_body['coverage_id']}",
            token=token,
        )
        self._assert_error(blocked, blocked_body, 409, "primary_coverage")
        self.assertEqual(blocked_body["error"]["message"], "Choose another primary plan before removing this one.")
        self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{coverage_id}",
            {"is_primary": True},
            token=token,
        )
        self._call("DELETE", f"/v1/accounts/{user_id}/coverage/{added_body['coverage_id']}", token=token)
        only, only_body = self._call(
            "PATCH",
            f"/v1/accounts/{user_id}/coverage/{coverage_id}",
            {"is_primary": False},
            token=token,
        )
        self.assertEqual(only, 200)
        self.assertTrue(only_body["is_primary"])
        bare, bare_body = self._call("DELETE", f"/v1/accounts/{user_id}/coverage", token=token)
        self._assert_error(bare, bare_body, 405, "method_not_allowed")
        self._call("POST", f"/v1/accounts/{user_id}/disable", token=admin)
        disabled, disabled_body = self._call(
            "DELETE",
            f"/v1/accounts/{user_id}/coverage/{coverage_id}",
            token=token,
        )
        self._assert_error(disabled, disabled_body, 403, "account_disabled")

        casey_extra = self._plan_id()
        try:
            opened, opened_body = self._call(
                "PUT",
                f"/v1/accounts/{CASEY}/coverage",
                self._plan(casey_extra, is_primary=True),
                token=admin,
            )
            self.assertEqual(opened, 201)
            refused, refused_body = self._call(
                "PATCH",
                f"/v1/accounts/{CASEY}/coverage/{CASEY_PLAN}",
                {"is_primary": True},
                token=admin,
            )
            self._assert_error(refused, refused_body, 409, "coverage_ended")
            self.assertTrue(self._is_primary(opened_body["coverage_id"]))
        finally:
            if self._plans(CASEY) > 1:
                current = self.owner.execute(
                    "SELECT coverage_id FROM app.patient_health_coverage WHERE patient_id = %s AND coverage_id <> %s",
                    (CASEY, CASEY_PLAN),
                ).fetchall()
                for (extra_id,) in current:
                    if not self._is_primary(extra_id):
                        self._call("DELETE", f"/v1/accounts/{CASEY}/coverage/{extra_id}", token=admin)
                    else:
                        self._call(
                            "PATCH",
                            f"/v1/accounts/{CASEY}/coverage/{CASEY_PLAN}",
                            {"is_primary": True, "coverage_end": "2026-11-25"},
                            token=admin,
                        )
                        self._call("DELETE", f"/v1/accounts/{CASEY}/coverage/{extra_id}", token=admin)
                self.owner.execute(
                    "UPDATE app.patient_health_coverage SET coverage_end = '2024-12-31' WHERE coverage_id = %s",
                    (CASEY_PLAN,),
                )

    def test_disable_enable_and_session_refusals(self) -> None:
        admin = self._token("admin@example.com")
        user_id = self._member(admin)
        token = self._token(self._address(user_id))
        officer = self._token("office-maine@example.com")
        unknown, unknown_body = self._call("POST", "/v1/sessions", {"email": "missing@example.com"})
        self._assert_error(unknown, unknown_body, 401, "unknown_email", absent=("missing@example.com",))
        first = token
        second = self._token(self._address(user_id))
        replaced, replaced_body = self._call("GET", "/v1/sessions/current", token=first)
        self._assert_error(replaced, replaced_body, 401, "session_invalid")
        signed_out, empty = self._call("DELETE", "/v1/sessions/current", token=second)
        self.assertEqual(signed_out, 204)
        self.assertIsNone(empty)
        revoked, revoked_body = self._call("GET", "/v1/sessions/current", token=second)
        self._assert_error(revoked, revoked_body, 401, "session_invalid")
        current = self._token(self._address(user_id))
        self.owner.execute(
            "UPDATE app.users SET token_expires_at = %s WHERE id = %s",
            (NOW, user_id),
        )
        expired, expired_body = self._call("GET", "/v1/sessions/current", token=current)
        self._assert_error(expired, expired_body, 401, "session_invalid")

        fresh = self._token(self._address(user_id))
        denied, denied_body = self._call("POST", f"/v1/accounts/{user_id}/disable", token=officer)
        self._assert_error(denied, denied_body, 403, "permission_denied")
        self._call("POST", f"/v1/accounts/{user_id}/disable", token=admin)
        self._call("POST", f"/v1/accounts/{user_id}/disable", token=admin)
        stored_hash = self.owner.execute("SELECT token_hash FROM app.users WHERE id = %s", (user_id,)).fetchone()[0]
        still, still_body = self._call("POST", "/v1/sessions", {"email": self._address(user_id)})
        self._assert_error(still, still_body, 403, "account_disabled")
        self.assertEqual(
            self.owner.execute("SELECT token_hash FROM app.users WHERE id = %s", (user_id,)).fetchone()[0],
            stored_hash,
        )
        disabled, disabled_body = self._call("GET", "/v1/sessions/current", token=fresh)
        self._assert_error(disabled, disabled_body, 403, "account_disabled")
        self._call("POST", f"/v1/accounts/{user_id}/enable", token=admin)
        self._call("POST", f"/v1/accounts/{user_id}/enable", token=admin)
        after, after_body = self._call("GET", "/v1/sessions/current", token=fresh)
        self._assert_error(after, after_body, 401, "session_invalid")
        self._token(self._address(user_id))
        missing, missing_body = self._call("POST", f"/v1/accounts/{UNKNOWN}/enable", token=admin)
        self._assert_error(missing, missing_body, 404, "unknown_user", absent=(UNKNOWN,))
        unauthenticated, unauthenticated_body = self._call("POST", f"/v1/accounts/{user_id}/enable")
        self._assert_error(unauthenticated, unauthenticated_body, 401, "session_invalid")

    def test_permission_refusals(self) -> None:
        admin = self._token("admin@example.com")
        officer = self._token("office-maine@example.com")
        member = self._member(admin)
        member_token = self._token(self._address(member))
        hidden, hidden_body = self._call("GET", f"/v1/users/{ADMIN}/permissions", token=officer)
        self._assert_error(hidden, hidden_body, 403, "permission_denied")
        self_read, self_body = self._call("GET", f"/v1/users/{member.upper()}/permissions", token=member_token)
        self.assertEqual(self_read, 200)
        self.assertEqual(self_body["user_id"], member)
        unknown, unknown_body = self._call("GET", f"/v1/users/{UNKNOWN}/permissions", token=admin)
        self._assert_error(unknown, unknown_body, 404, "unknown_user", absent=(UNKNOWN,))
        shape, shape_body = self._call("GET", "/v1/users/not-a-uuid/permissions", token=admin)
        self._assert_error(shape, shape_body, 404, "not_found")
        unsigned, unsigned_body = self._call("GET", f"/v1/users/{member}/permissions")
        self._assert_error(unsigned, unsigned_body, 401, "session_invalid")

        plain = self._member(admin)
        covered = self._member(admin)
        self._call("PUT", f"/v1/accounts/{covered}/coverage", self._plan(self._plan_id()), token=admin)
        stayed, stayed_body = self._call(
            "PUT",
            f"/v1/users/{covered}/permissions",
            {
                "user_type": "officer",
                "practice_name": "North Clinic",
                "timezone": "America/New_York",
                "patient_ids": [],
            },
            token=admin,
        )
        self._assert_error(stayed, stayed_body, 409, "account_in_use")
        self.assertEqual(stayed_body["error"]["message"], "This member has a coverage row, so the type stays member.")
        self.assertEqual(self._user_type(covered), "member")
        absent, absent_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {
                "user_type": "officer",
                "practice_name": "North Clinic",
                "timezone": "America/New_York",
                "patient_ids": [UNKNOWN],
            },
            token=admin,
        )
        self._assert_error(absent, absent_body, 404, "unknown_user")
        self.assertEqual(absent_body["error"]["message"], "This patient does not exist.")
        self.assertNotIn(UNKNOWN, json.dumps(absent_body))
        role, role_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {
                "user_type": "reviewer",
                "patient_ids": [MAINE],
            },
            token=admin,
        )
        self._assert_error(role, role_body, 400, "invalid_permissions")
        self.assertEqual(role_body["error"]["message"], "Each patient is a member account.")
        typed, typed_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {"user_type": "auditor"},
            token=admin,
        )
        self._assert_error(typed, typed_body, 400, "invalid_permissions", absent=("auditor",))
        practice, practice_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {"user_type": "officer", "timezone": "America/New_York", "patient_ids": []},
            token=admin,
        )
        self._assert_error(practice, practice_body, 400, "invalid_permissions")
        zone, zone_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {
                "user_type": "officer",
                "practice_name": "North Clinic",
                "timezone": "Not/AZone",
                "patient_ids": [],
            },
            token=admin,
        )
        self._assert_error(zone, zone_body, 400, "invalid_permissions", absent=("Not/AZone",))
        linked, linked_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {"user_type": "member", "patient_ids": []},
            token=admin,
        )
        self._assert_error(linked, linked_body, 400, "invalid_permissions")
        repeated, repeated_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {
                "user_type": "reviewer",
                "patient_ids": [member, member],
            },
            token=admin,
        )
        self._assert_error(repeated, repeated_body, 400, "invalid_permissions")
        caller, caller_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {"user_type": "member"},
            token=officer,
        )
        self._assert_error(caller, caller_body, 403, "permission_denied")
        missing, missing_body = self._call("PUT", f"/v1/users/{UNKNOWN}/permissions", {"user_type": "member"}, token=admin)
        self._assert_error(missing, missing_body, 404, "unknown_user")
        self.assertEqual(missing_body["error"]["message"], "This account does not exist.")
        posted, posted_body = self._call(
            "POST",
            f"/v1/users/{plain}/permissions",
            {"user_type": "member"},
            token=admin,
        )
        self._assert_error(posted, posted_body, 405, "method_not_allowed")
        removed, removed_body = self._call(
            "PUT",
            "/v1/user-types/officer/permissions",
            {"permissions": OFFICER_PERMISSIONS},
            token=admin,
        )
        self._assert_error(removed, removed_body, 404, "not_found")

        granted, granted_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {
                "user_type": "officer",
                "practice_name": " North Clinic ",
                "timezone": " America/New_York ",
                "patient_ids": [member],
            },
            token=admin,
        )
        self.assertEqual(granted, 200)
        self.assertEqual(granted_body["practice_name"], "North Clinic")
        self.assertEqual(granted_body["timezone"], "America/New_York")
        self.assertEqual(granted_body["patient_ids"], [member])
        left, left_body = self._call(
            "PUT",
            f"/v1/users/{plain}/permissions",
            {"user_type": "member"},
            token=admin,
        )
        self.assertEqual(left, 200)
        self.assertEqual(left_body["user_type"], "member")
        self.assertEqual(left_body["patient_ids"], [])
        self.assertIsNone(self._patients(plain))

    def _call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        token: str | None = None,
        raw: bytes | None = None,
    ) -> tuple[int, Any]:
        headers = {}
        data = raw
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status = response.status
                payload = response.read()
        except urllib.error.HTTPError as error:
            status = error.code
            payload = error.read()
        if payload == b"":
            return status, None
        return status, json.loads(payload)

    def _assert_error(
        self,
        status: int,
        body: Any,
        expected: int,
        code: str,
        *,
        absent: tuple[str, ...] = (),
    ) -> None:
        self.assertEqual(status, expected)
        self.assertEqual(body["error"]["code"], code)
        self.assertEqual(body["error"]["issues"], [])
        encoded = json.dumps(body)
        for item in absent:
            self.assertNotIn(item, encoded)

    def _token(self, email: str) -> str:
        status, body = self._call("POST", "/v1/sessions", {"email": email})
        self.assertEqual(status, 200, body)
        token = body["token"]
        self.assertIsInstance(token, str)
        self.assertNotEqual(token, "")
        return token

    def _member(self, admin: str) -> str:
        email = self._email()
        status, body = self._call(
            "POST",
            "/v1/accounts",
            {"name": "Listed Member", "email": email},
            token=admin,
        )
        self.assertEqual(status, 201, body)
        return body["user_id"]

    def _officer(self, admin: str) -> str:
        status, body = self._call(
            "POST",
            "/v1/accounts",
            {
                "name": "North Clinic",
                "email": self._email(),
                "user_type": "officer",
                "practice_name": "North Clinic",
                "timezone": "America/New_York",
            },
            token=admin,
        )
        self.assertEqual(status, 201, body)
        return body["user_id"]

    def _reviewer(self, admin: str) -> str:
        user_id = self._member(admin)
        status, body = self._call(
            "PUT",
            f"/v1/users/{user_id}/permissions",
            {"user_type": "reviewer", "patient_ids": []},
            token=admin,
        )
        self.assertEqual(status, 200, body)
        return user_id

    def _email(self) -> str:
        ApolloGaiaTest._seq += 1
        return f"person{ApolloGaiaTest._seq}@example.com"

    def _plan_id(self) -> str:
        ApolloGaiaTest._seq += 1
        return f"OXB-{ApolloGaiaTest._seq}"

    def _plan(self, plan_id: str, **extra: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "health_plan_name": "Oxbridge PPO",
            "health_plan_id": plan_id,
            "coverage_start": "2026-01-01",
            "coverage_end": "2028-12-31",
        }
        body.update(extra)
        return body

    def _address(self, user_id: str) -> str:
        row = self.owner.execute("SELECT email::text FROM app.users WHERE id = %s", (user_id,)).fetchone()
        self.assertIsNotNone(row)
        return row[0]

    def _name(self, user_id: str) -> str:
        row = self.owner.execute("SELECT name FROM app.users WHERE id = %s", (user_id,)).fetchone()
        self.assertIsNotNone(row)
        return row[0]

    def _user_type(self, user_id: str) -> str | None:
        row = self.owner.execute("SELECT user_type FROM app.users WHERE id = %s", (user_id,)).fetchone()
        if row is None:
            return None
        return row[0]

    def _plans(self, user_id: str) -> int:
        row = self.owner.execute(
            "SELECT count(*) FROM app.patient_health_coverage WHERE patient_id = %s",
            (user_id,),
        ).fetchone()
        return int(row[0])

    def _is_primary(self, coverage_id: str) -> bool:
        row = self.owner.execute(
            "SELECT is_primary FROM app.patient_health_coverage WHERE coverage_id = %s",
            (coverage_id,),
        ).fetchone()
        self.assertIsNotNone(row)
        return bool(row[0])

    def _requests(self, user_id: str) -> int:
        row = self.owner.execute(
            "SELECT count(*) FROM app.requests WHERE patient_id = %s",
            (user_id,),
        ).fetchone()
        return int(row[0])

    def _patients(self, user_id: str) -> list[str] | None:
        row = self.owner.execute(
            "SELECT patient_ids FROM app.patients WHERE doctor_id = %s",
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        return [str(patient_id) for patient_id in row[0]]

    def _coverage_id(self, health_plan_id: str) -> str:
        row = self.owner.execute(
            "SELECT coverage_id::text FROM app.patient_health_coverage WHERE health_plan_id = %s",
            (health_plan_id,),
        ).fetchone()
        assert row is not None
        return row[0]

    def _user_meta(self, user_id: str) -> tuple[str, str, str | None]:
        row = self.owner.execute(
            "SELECT name, email::text, practice_name FROM app.users WHERE id = %s",
            (user_id,),
        ).fetchone()
        assert row is not None
        return row[0], row[1], row[2]

    def _insert_snapshot(
        self,
        *,
        request_id: str,
        version: int,
        action: str,
        changed_by: str,
        changed_at: str,
        record: dict[str, Any],
    ) -> None:
        name, email, _ = self._user_meta(changed_by)
        self.owner.execute(
            """
            INSERT INTO app.request_workflows (
              request_id, version, action, actor_kind, changed_by, changed_by_name,
              changed_by_email, changed_at, request_record
            ) VALUES (%s, %s, %s, 'user', %s, %s, %s, %s, %s)
            """,
            (request_id, version, action, changed_by, name, email, changed_at, Jsonb(record)),
        )

    def _pending(
        self,
        *,
        patient_id: str,
        requester_id: str,
        assigned_to: str | None = None,
        coverage_id: str | None = None,
    ) -> None:
        request_id = str(uuid.uuid4())
        _, _, practice = self._user_meta(requester_id)
        practice_name = practice or "Maine Orthopedics"
        cov_id = coverage_id or "a11ce001-1111-4222-8333-444455556601"
        assigned_at = "2026-11-25T18:10:00Z" if assigned_to is not None else None
        version = 2 if assigned_to is not None else 1
        with self.owner.transaction():
            self.owner.execute(
                """
                INSERT INTO app.requests (
                  id, patient_id, requester_id, practice_name, procedures, diagnosis,
                  date_of_service, coverage_id, approval_status, assigned_to, assigned_at, version
                ) VALUES (%s, %s, %s, %s, %s, 'M54.5', '2026-12-01', %s, 'pending', %s, %s, %s)
                """,
                (request_id, patient_id, requester_id, practice_name, Jsonb(_PENDING), cov_id, assigned_to, assigned_at, version),
            )
            base_record: dict[str, Any] = {
                "id": request_id,
                "version": 1,
                "patient_id": patient_id,
                "requester_id": requester_id,
                "practice_name": practice_name,
                "diagnosis": "M54.5",
                "date_of_service": "2026-12-01",
                "coverage_id": cov_id,
                "coverage_note": None,
                "requester_notes": None,
                "approval_status": "pending",
                "assigned_to": None,
                "assigned_at": None,
                "last_reviewed_by": None,
                "last_reviewed_at": None,
                "procedures": _PENDING,
            }
            self._insert_snapshot(
                request_id=request_id,
                version=1,
                action="submitted",
                changed_by=requester_id,
                changed_at="2026-11-25T18:00:00Z",
                record=base_record,
            )
            if assigned_to is not None:
                self._insert_snapshot(
                    request_id=request_id,
                    version=2,
                    action="picked_up",
                    changed_by=assigned_to,
                    changed_at="2026-11-25T18:10:00Z",
                    record={**base_record, "version": 2, "assigned_to": assigned_to, "assigned_at": assigned_at},
                )

    def _decided(self, *, patient_id: str, requester_id: str, reviewer_id: str) -> None:
        request_id = str(uuid.uuid4())
        _, _, practice = self._user_meta(requester_id)
        practice_name = practice or "Maine Orthopedics"
        cov_id = "a11ce001-1111-4222-8333-444455556601"
        reviewed_at = "2026-11-25T18:20:00Z"
        with self.owner.transaction():
            self.owner.execute(
                """
                INSERT INTO app.requests (
                  id, patient_id, requester_id, practice_name, procedures, diagnosis, date_of_service,
                  coverage_id, approval_status, last_reviewed_by, last_reviewed_at, version
                ) VALUES (%s, %s, %s, %s, %s, 'M54.5', '2026-12-01', %s, 'approved', %s, %s, 2)
                """,
                (request_id, patient_id, requester_id, practice_name, Jsonb(_APPROVED), cov_id, reviewer_id, reviewed_at),
            )
            base_record: dict[str, Any] = {
                "id": request_id,
                "version": 1,
                "patient_id": patient_id,
                "requester_id": requester_id,
                "practice_name": practice_name,
                "diagnosis": "M54.5",
                "date_of_service": "2026-12-01",
                "coverage_id": cov_id,
                "coverage_note": None,
                "requester_notes": None,
                "approval_status": "pending",
                "assigned_to": None,
                "assigned_at": None,
                "last_reviewed_by": None,
                "last_reviewed_at": None,
                "procedures": _PENDING,
            }
            self._insert_snapshot(
                request_id=request_id,
                version=1,
                action="submitted",
                changed_by=requester_id,
                changed_at="2026-11-25T18:00:00Z",
                record=base_record,
            )
            self._insert_snapshot(
                request_id=request_id,
                version=2,
                action="decided",
                changed_by=reviewer_id,
                changed_at=reviewed_at,
                record={
                    **base_record,
                    "version": 2,
                    "approval_status": "approved",
                    "last_reviewed_by": reviewer_id,
                    "last_reviewed_at": reviewed_at,
                    "procedures": _APPROVED,
                },
            )

    def _withdrawn(self, *, patient_id: str, requester_id: str, coverage_id: str) -> None:
        request_id = str(uuid.uuid4())
        _, _, practice = self._user_meta(requester_id)
        practice_name = practice or "Maine Orthopedics"
        with self.owner.transaction():
            self.owner.execute(
                """
                INSERT INTO app.requests (
                  id, patient_id, requester_id, practice_name, procedures, diagnosis,
                  date_of_service, coverage_id, approval_status, version
                ) VALUES (%s, %s, %s, %s, %s, 'M54.5', '2026-12-01', %s, 'withdrawn', 2)
                """,
                (request_id, patient_id, requester_id, practice_name, Jsonb(_PENDING), coverage_id),
            )
            base_record: dict[str, Any] = {
                "id": request_id,
                "version": 1,
                "patient_id": patient_id,
                "requester_id": requester_id,
                "practice_name": practice_name,
                "diagnosis": "M54.5",
                "date_of_service": "2026-12-01",
                "coverage_id": coverage_id,
                "coverage_note": None,
                "requester_notes": None,
                "approval_status": "pending",
                "assigned_to": None,
                "assigned_at": None,
                "last_reviewed_by": None,
                "last_reviewed_at": None,
                "procedures": _PENDING,
            }
            self._insert_snapshot(
                request_id=request_id,
                version=1,
                action="submitted",
                changed_by=requester_id,
                changed_at="2026-11-25T18:00:00Z",
                record=base_record,
            )
            self._insert_snapshot(
                request_id=request_id,
                version=2,
                action="withdrawn",
                changed_by=requester_id,
                changed_at="2026-11-25T18:30:00Z",
                record={**base_record, "version": 2, "approval_status": "withdrawn"},
            )
