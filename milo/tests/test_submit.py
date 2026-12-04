"""SubmitRequest checks every filing rule before it writes."""

from __future__ import annotations

import io
import json
import logging
import unittest
from datetime import datetime, timezone
from typing import Any

from gaia.client import GaiaError

from milo.apollo import ApolloError
from milo.http import App

NOW = datetime(2026, 11, 25, 18, 0, tzinfo=timezone.utc)
OFFICER = "1a2b3c4d-5555-4666-8777-888899990000"
PATIENT = "6b9f1c2a-1111-4222-8333-444455556666"
PRIMARY = "a11ce001-1111-4222-8333-444455556601"
OTHER = "9e2a4f5d-2222-4333-8444-555566667777"
SESSION = "example-officer-token"
KEY = "8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d"
NOTE = "Low back pain, conservative care completed."


def _officer(**overrides: object) -> dict[str, Any]:
    profile: dict[str, Any] = {
        "user_id": OFFICER,
        "name": "Maine Orthopedics",
        "email": "office-maine@example.com",
        "user_type": "officer",
        "permissions": ["submit_request", "view_practice_requests", "view_clinical_note"],
        "practice_name": "Maine Orthopedics",
        "timezone": "America/New_York",
        "patient_ids": [PATIENT],
    }
    profile.update(overrides)
    return profile


def _body(**overrides: object) -> dict[str, Any]:
    body: dict[str, Any] = {
        "patient_id": PATIENT,
        "diagnosis": "M54.5",
        "date_of_service": "2026-12-01",
        "requester_notes": NOTE,
        "procedures": [
            {"code": "99213", "code_system": "cpt", "units": 1},
            {"code": "72148", "code_system": "cpt", "units": 1},
        ],
    }
    body.update(overrides)
    return body


class _Sessions:
    def __init__(self, profile: dict[str, Any] | None = None) -> None:
        self.profile = _officer() if profile is None else profile
        self.tokens: list[str] = []
        self.error: ApolloError | None = None

    def resolve(self, token: str) -> dict[str, Any]:
        self.tokens.append(token)
        if self.error is not None:
            raise self.error
        return self.profile


class _Store:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.requests: list[dict[str, Any]] = []
        self.operations: list[list[dict[str, Any]]] = []
        self.names = {PATIENT: "Alex Rivera", OTHER: "Dana Cho"}
        self.plans: dict[str, list[dict[str, Any]]] = {
            PATIENT: [
                {
                    "coverage_id": PRIMARY,
                    "health_plan_id": "OXB-1001",
                    "coverage_start": "2020-01-01",
                    "coverage_end": "2028-12-31",
                    "is_primary": True,
                }
            ],
            OTHER: [
                {
                    "coverage_id": "a11ce004-1111-4222-8333-444455556604",
                    "health_plan_id": "OXB-1004",
                    "coverage_start": "2020-01-01",
                    "coverage_end": "2028-12-31",
                    "is_primary": True,
                }
            ],
        }
        self.fail: str | None = None
        self.miss_idempotency = 0

    def select(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(("select", body["table"]))
        if self.fail == "select":
            raise GaiaError(0, "gaia_unavailable", "Gaia is not reachable.")
        filters = {item["column"]: item["value"] for item in body["filters"]}
        if body["table"] == "requests":
            if self.miss_idempotency:
                self.miss_idempotency -= 1
                return {"rows": []}
            rows = [
                row
                for row in self.requests
                if row["requester_id"] == filters["requester_id"] and row["idempotency_key"] == filters["idempotency_key"]
            ]
            return {"rows": rows[:1]}
        if body["table"] == "users":
            name = self.names.get(filters["id"])
            return {"rows": [] if name is None else [{"name": name}]}
        if "coverage_id" in filters:
            rows = [
                plan
                for plans in self.plans.values()
                for plan in plans
                if plan["coverage_id"] == filters["coverage_id"]
            ]
            return {"rows": rows[:1]}
        return {"rows": list(self.plans.get(filters["patient_id"], []))}

    def transaction(self, operations: list[dict[str, Any]]) -> dict[str, Any]:
        self.calls.append(("transaction", "requests"))
        self.operations.append(operations)
        if self.fail == "unique":
            raise GaiaError(409, "constraint_violation", "constraint failed", "requests_idempotency_key_unique")
        row = operations[0]["rows"][0]
        self.requests.append(row)
        return {"results": [{"rows": [row]}, {"rows": operations[1]["rows"]}]}


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def _call(
    app: App,
    body: object = None,
    *,
    method: str = "POST",
    authorization: str | None = f"Bearer {SESSION}",
    idempotency_key: str | None = None,
    raw: bytes | None = None,
) -> tuple[int, Any]:
    payload = b"" if raw is None and body is None else raw if raw is not None else json.dumps(body).encode()
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": "/v1/authorizations",
        "CONTENT_LENGTH": str(len(payload)),
        "wsgi.input": io.BytesIO(payload),
    }
    if authorization is not None:
        environ["HTTP_AUTHORIZATION"] = authorization
    if idempotency_key is not None:
        environ["HTTP_IDEMPOTENCY_KEY"] = idempotency_key
    captured: dict[str, str] = {}

    def start_response(status: str, _headers: list[tuple[str, str]]) -> None:
        captured["status"] = status

    rendered = b"".join(app(environ, start_response))
    return int(captured["status"].split()[0]), json.loads(rendered)


class SubmitRequestTest(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = _Capture()
        self.log = logging.getLogger("milo.http")
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)
        self.sessions = _Sessions()
        self.store = _Store()
        self.app = App(self.store, self.sessions, clock=lambda: NOW)

    def tearDown(self) -> None:
        self.log.removeHandler(self.handler)

    def test_example_creates_a_pending_request_and_its_submitted_step(self) -> None:
        status, body = _call(self.app, _body(), idempotency_key=KEY)
        self.assertEqual(status, 201)
        self.assertEqual(body["patient_id"], PATIENT)
        self.assertEqual(body["patient_name"], "Alex Rivera")
        self.assertEqual(body["practice_name"], "Maine Orthopedics")
        self.assertEqual(body["health_plan_id"], "OXB-1001")
        self.assertIsNone(body["coverage_note"])
        self.assertEqual(body["diagnosis"], "M54.5")
        self.assertEqual(body["date_of_service"], "2026-12-01")
        self.assertEqual(body["approval_status"], "pending")
        self.assertEqual(body["requester_notes"], NOTE)
        self.assertEqual(body["created_at"], "2026-11-25T18:00:00Z")
        self.assertEqual(
            body["procedures"],
            [
                {"line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending"},
                {"line_number": 2, "code": "72148", "code_system": "cpt", "units": 1, "decision": "pending"},
            ],
        )
        self.assertNotIn("denial_reason", body["procedures"][0])
        request, workflow = self.store.operations[0]
        stored = request["rows"][0]
        self.assertEqual(stored["id"], body["id"])
        self.assertEqual(stored["requester_id"], OFFICER)
        self.assertEqual(stored["approval_status"], "pending")
        self.assertEqual(stored["idempotency_key"], KEY)
        self.assertEqual(stored["coverage_id"], PRIMARY)
        self.assertIsNone(stored["coverage_note"])
        self.assertEqual(stored["procedures"][0]["denial_reason"], None)
        self.assertEqual(stored["procedures"][0]["decision"], "pending")
        step = workflow["rows"][0]["steps"][0]
        self.assertEqual(step["action"], "submitted")
        self.assertEqual(step["actor_kind"], "user")
        self.assertEqual(step["actor_user_id"], OFFICER)
        self.assertEqual(step["at"], "2026-11-25T18:00:00Z")
        self.assertIsNone(step["assigned_to"])
        self.assertIsNone(step["outcome"])
        self.assertEqual(self.sessions.tokens, [SESSION])
        logged = "\n".join(self.handler.messages)
        self.assertIn("POST /v1/authorizations 201", logged)
        self.assertNotIn(SESSION, logged)
        self.assertNotIn("Alex Rivera", logged)
        self.assertNotIn("Low back pain", logged)

    def test_one_non_primary_plan_is_used_when_the_primary_does_not_cover_the_date(self) -> None:
        self.store.plans[PATIENT] = [
            {
                "coverage_id": "a11ce0a1-1111-4222-8333-4444555566a1",
                "health_plan_id": "OXB-OLD",
                "coverage_start": "2020-01-01",
                "coverage_end": "2026-11-01",
                "is_primary": True,
            },
            {
                "coverage_id": "a11ce0a2-1111-4222-8333-4444555566a2",
                "health_plan_id": "OXB-NEW",
                "coverage_start": "2026-11-02",
                "coverage_end": "2028-12-31",
                "is_primary": False,
            },
        ]
        status, body = _call(self.app, _body())
        self.assertEqual(status, 201)
        self.assertEqual(body["health_plan_id"], "OXB-NEW")
        self.assertEqual(body["coverage_note"], "A non-primary plan, OXB-NEW, was used for this request.")
        self.assertEqual(self.store.requests[0]["coverage_id"], "a11ce0a2-1111-4222-8333-4444555566a2")

    def test_several_covering_plans_ask_the_office_to_choose(self) -> None:
        self.store.plans[PATIENT] = [
            {
                "coverage_id": "a11ce0b1-1111-4222-8333-4444555566b1",
                "health_plan_id": "OXB-OLD",
                "coverage_start": "2020-01-01",
                "coverage_end": "2026-11-01",
                "is_primary": True,
            },
            {
                "coverage_id": "a11ce0b2-1111-4222-8333-4444555566b2",
                "health_plan_id": "OXB-NEW",
                "coverage_start": "2026-11-02",
                "coverage_end": "2028-12-31",
                "is_primary": False,
            },
            {
                "coverage_id": "a11ce0b3-1111-4222-8333-4444555566b3",
                "health_plan_id": "OXB-ALT",
                "coverage_start": "2026-01-01",
                "coverage_end": "2028-12-31",
                "is_primary": False,
            },
        ]
        status, body = _call(self.app, _body())
        self.assertEqual(status, 201)
        self.assertIsNone(body["health_plan_id"])
        self.assertEqual(body["coverage_note"], "More than one plan covers the date of service. Choose a plan.")
        self.assertIsNone(self.store.requests[0]["coverage_id"])
        self.assertEqual(len(self.store.requests), 1)

    def test_a_date_no_plan_covers_still_creates_the_request(self) -> None:
        self.store.plans[PATIENT] = [
            {
                "coverage_id": "a11ce0c1-1111-4222-8333-4444555566c1",
                "health_plan_id": "OXB-OLD",
                "coverage_start": "2020-01-01",
                "coverage_end": "2024-12-31",
                "is_primary": True,
            }
        ]
        status, body = _call(self.app, _body())
        self.assertEqual(status, 201)
        self.assertIsNone(body["health_plan_id"])
        self.assertIsNone(body["coverage_note"])
        self.assertIsNone(self.store.requests[0]["coverage_id"])
        self.assertEqual(len(self.store.requests), 1)

    def test_hcpcs_codes_are_stored_uppercased(self) -> None:
        status, body = _call(
            self.app,
            _body(procedures=[{"code": "e1399", "code_system": "HCPCS", "units": 30}]),
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["procedures"][0]["code"], "E1399")
        self.assertEqual(body["procedures"][0]["code_system"], "hcpcs")
        self.assertEqual(body["procedures"][0]["units"], 30)

    def test_every_filing_issue_is_returned_and_nothing_is_written(self) -> None:
        self.sessions.profile = _officer(patient_ids=[])
        self.store.plans[PATIENT] = [
            {
                "coverage_id": "a11ce0d1-1111-4222-8333-4444555566d1",
                "health_plan_id": "OXB-1003",
                "coverage_start": "2020-01-01",
                "coverage_end": "2024-12-31",
                "is_primary": True,
            }
        ]
        status, body = _call(
            self.app,
            _body(
                diagnosis="back pain",
                date_of_service="2026-11-24",
                requester_notes="x" * 10001,
                procedures=[
                    {"code": "9921", "code_system": "cpt", "units": 0},
                    {"code": "99213", "code_system": "cpt", "units": 40},
                    {"code": "99213", "code_system": "icd", "units": 1},
                ]
                + [{"code": "99213", "code_system": "cpt", "units": 1}] * 18,
            ),
            idempotency_key=KEY,
        )
        self.assertEqual(status, 422)
        self.assertEqual(body["error"]["code"], "submission_invalid")
        self.assertEqual(
            body["error"]["message"],
            "The submission was rejected. Fix the issues listed and resubmit.",
        )
        codes = [issue["code"] for issue in body["error"]["issues"]]
        self.assertEqual(
            codes,
            [
                "patient_not_linked",
                "date_of_service_in_the_past",
                "diagnosis_invalid",
                "too_many_procedures",
                "procedure_code_invalid",
                "units_invalid",
                "units_too_high",
                "procedure_code_system_invalid",
                "requester_notes_too_long",
            ],
        )
        high = next(issue for issue in body["error"]["issues"] if issue["code"] == "units_too_high")
        self.assertEqual(high["field"], "procedures[1].units")
        self.assertIn("Procedure 99213 lists 40 units", high["message"])
        self.assertEqual(self.store.requests, [])
        self.assertNotIn(("transaction", "requests"), self.store.calls)
        logged = "\n".join(self.handler.messages)
        self.assertIn("POST /v1/authorizations 422 submission_invalid", logged)
        self.assertNotIn("x" * 20, logged)

    def test_today_and_365_days_out_are_accepted(self) -> None:
        for service_date in ("2026-11-25", "2027-11-25"):
            with self.subTest(service_date=service_date):
                status, body = _call(self.app, _body(date_of_service=service_date, requester_notes=None))
                self.assertEqual(status, 201)
                self.assertEqual(body["date_of_service"], service_date)
                self.assertIsNone(body["requester_notes"])

    def test_a_date_366_days_out_is_too_far(self) -> None:
        status, body = _call(self.app, _body(date_of_service="2027-11-26"))
        self.assertEqual(status, 422)
        self.assertEqual([issue["code"] for issue in body["error"]["issues"]], ["date_of_service_too_far"])
        self.assertEqual(self.store.requests, [])

    def test_the_date_window_uses_the_officers_timezone(self) -> None:
        late = datetime(2026, 11, 26, 6, 0, tzinfo=timezone.utc)
        hawaii = App(self.store, _Sessions(_officer(timezone="Pacific/Honolulu")), clock=lambda: late)
        maine = App(self.store, _Sessions(_officer(timezone="America/New_York")), clock=lambda: late)
        accepted, _ = _call(hawaii, _body(date_of_service="2026-11-25"))
        refused, refused_body = _call(maine, _body(date_of_service="2026-11-25"))
        self.assertEqual(accepted, 201)
        self.assertEqual([issue["code"] for issue in refused_body["error"]["issues"]], ["date_of_service_in_the_past"])

    def test_the_same_key_and_body_return_the_stored_request(self) -> None:
        first, created = _call(self.app, _body(diagnosis="m54.5"), idempotency_key=KEY)
        second, replayed = _call(
            self.app,
            _body(diagnosis=" M54.5 ", procedures=[{"code": "99213", "code_system": "CPT", "units": 1}, {"code": "72148", "code_system": "cpt", "units": 1}]),
            idempotency_key=KEY,
        )
        self.assertEqual(first, 201)
        self.assertEqual(second, 201)
        self.assertEqual(replayed["id"], created["id"])
        self.assertEqual(len(self.store.requests), 1)
        self.assertEqual([kind for kind, _table in self.store.calls].count("transaction"), 1)

    def test_the_same_key_with_a_different_body_conflicts(self) -> None:
        _call(self.app, _body(), idempotency_key=KEY)
        status, body = _call(self.app, _body(diagnosis="M54.6"), idempotency_key=KEY)
        self.assertEqual(status, 409)
        self.assertEqual(body["error"]["code"], "idempotency_conflict")
        self.assertEqual(len(self.store.requests), 1)
        self.assertNotIn(KEY, body["error"]["message"])

    def test_a_refused_call_does_not_remember_the_key(self) -> None:
        refused, _ = _call(self.app, _body(date_of_service="2026-11-24"), idempotency_key=KEY)
        accepted, _ = _call(self.app, _body(), idempotency_key=KEY)
        self.assertEqual(refused, 422)
        self.assertEqual(accepted, 201)
        self.assertEqual(len(self.store.requests), 1)

    def test_a_unique_key_race_returns_the_request_that_won(self) -> None:
        winner = {
            "id": "9c0d1e2f-3333-4444-8555-666677778888",
            "patient_id": PATIENT,
            "requester_id": OFFICER,
            "diagnosis": "M54.5",
            "date_of_service": "2026-12-01",
            "requester_notes": NOTE,
            "procedures": [
                {"line_number": 1, "code": "99213", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": None},
                {"line_number": 2, "code": "72148", "code_system": "cpt", "units": 1, "decision": "pending", "denial_reason": None},
            ],
            "idempotency_key": KEY,
            "created_at": "2026-11-25T18:00:00Z",
        }
        self.store.requests.append(winner)
        self.store.miss_idempotency = 1
        self.store.fail = "unique"
        status, body = _call(self.app, _body(), idempotency_key=KEY)
        self.assertEqual(status, 201)
        self.assertEqual(body["id"], winner["id"])

    def test_an_unusable_office_profile_names_the_missing_field(self) -> None:
        cases = (
            ({"practice_name": "  "}, "This account has no practice name."),
            ({"timezone": ""}, "This account has no timezone."),
            ({"patient_ids": None}, "This account has no patient list."),
            ({"patient_ids": [PATIENT, 1]}, "A patient id on this account is not valid."),
        )
        for overrides, message in cases:
            with self.subTest(message=message):
                self.sessions.profile = _officer(**overrides)
                status, body = _call(self.app, _body())
                self.assertEqual(status, 500)
                self.assertEqual(body["error"]["code"], "internal_error")
                self.assertEqual(body["error"]["message"], message)
                self.assertEqual(self.store.calls, [])

    def test_a_caller_without_submit_request_is_refused_before_any_read(self) -> None:
        self.sessions.profile = _officer(permissions=["view_own_requests"], practice_name=None, timezone=None, patient_ids=None)
        status, body = _call(self.app, b"{", raw=b"{")
        self.assertEqual(status, 403)
        self.assertEqual(body["error"]["code"], "permission_denied")
        self.assertEqual(self.store.calls, [])

    def test_a_missing_or_disabled_session_is_refused_before_the_body(self) -> None:
        missing, missing_body = _call(self.app, b"{", authorization=None, raw=b"{")
        self.assertEqual(missing, 401)
        self.assertEqual(missing_body["error"]["code"], "session_invalid")
        self.assertEqual(self.sessions.tokens, [])
        self.sessions.error = ApolloError(403, "account_disabled", "This account is disabled.")
        disabled, disabled_body = _call(self.app, _body())
        self.assertEqual(disabled, 403)
        self.assertEqual(disabled_body["error"]["code"], "account_disabled")
        self.assertEqual(self.store.calls, [])

    def test_a_bad_shape_is_400_and_does_not_read_gaia(self) -> None:
        status, body = _call(self.app, {"user_id": OFFICER, "patient_id": PATIENT})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_submission")
        self.assertEqual(self.store.calls, [])
        status, body = _call(self.app, _body(date_of_service="2026-02-31"))
        self.assertEqual(status, 400)
        self.assertEqual(self.store.calls, [])

    def test_another_method_on_the_route_is_not_allowed(self) -> None:
        status, body = _call(self.app, method="PUT")
        self.assertEqual(status, 405)
        self.assertEqual(body["error"]["code"], "method_not_allowed")
        self.assertEqual(self.sessions.tokens, [])
        self.assertEqual(self.store.calls, [])
