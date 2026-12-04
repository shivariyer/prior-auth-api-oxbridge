"""ViewRequest returns the projection the caller is allowed to see."""

from __future__ import annotations

import io
import json
import logging
import unittest
from typing import Any

from gaia.client import GaiaError

from milo.apollo import ApolloError
from milo.http import App

ALEX = "6b9f1c2a-1111-4222-8333-444455556666"
BLAKE = "7c0e2d3b-2222-4333-8444-555566667777"
CASEY = "8d1f3e4c-3333-4444-8555-666677778888"
DANA = "9e2a4f5d-4444-4555-8666-777788889999"
MAINE = "1a2b3c4d-5555-4666-8777-888899990000"
HAWAII = "8d7c6b5a-4444-4555-8666-777788889999"
NURSE = "2b3c4d5e-6666-4777-8888-999900001111"
PHYSICIAN = "3c4d5e6f-7777-4888-8999-000011112222"
ADMIN = "4d5e6f70-8888-4999-8aaa-111122223333"
PRIMARY = "a11ce001-1111-4222-8333-444455556601"
PENDING = "a1000001-1111-4222-8333-444455556666"
QUEUE = "b2000002-1111-4222-8333-444455556666"
ASSIGNED = "c3000003-1111-4222-8333-444455556666"
DECIDED = "9c0d1e2f-3333-4444-8555-666677778888"
OTHER = "e5000005-1111-4222-8333-444455556666"
EXPIRED = "f6000006-1111-4222-8333-444455556666"
NOTE = "Low back pain, conservative care completed."
REASON = "Imaging is not indicated for this diagnosis."
TOKEN = "example-officer-token"


def _profile(user_id: str, permissions: list[str], **extra: object) -> dict[str, Any]:
    profile: dict[str, Any] = {
        "user_id": user_id,
        "permissions": permissions,
        "practice_name": None,
        "timezone": None,
        "patient_ids": None,
    }
    profile.update(extra)
    return profile


def _line(number: int, code: str, decision: str = "pending", reason: str | None = None) -> dict[str, Any]:
    return {
        "line_number": number,
        "code": code,
        "code_system": "cpt",
        "units": 1,
        "decision": decision,
        "denial_reason": reason,
    }


def _request(
    request_id: str,
    patient_id: str,
    requester_id: str,
    created_at: str,
    status: str = "pending",
    procedures: list[dict[str, Any]] | None = None,
    coverage_id: str | None = PRIMARY,
    note: str | None = None,
    reviewed_by: str | None = None,
    reviewed_at: str | None = None,
) -> dict[str, Any]:
    return {
        "id": request_id,
        "patient_id": patient_id,
        "requester_id": requester_id,
        "procedures": procedures if procedures is not None else [_line(1, "99213"), _line(2, "72148")],
        "diagnosis": "M54.5",
        "date_of_service": "2026-12-01",
        "coverage_id": coverage_id,
        "coverage_note": note,
        "requester_notes": NOTE,
        "approval_status": status,
        "last_reviewed_by": reviewed_by,
        "last_reviewed_at": reviewed_at,
        "created_at": created_at,
    }


class _Sessions:
    def __init__(self, profile: dict[str, Any]) -> None:
        self.profile = profile
        self.tokens: list[str] = []
        self.error: ApolloError | None = None

    def resolve(self, token: str) -> dict[str, Any]:
        self.tokens.append(token)
        if self.error is not None:
            raise self.error
        return self.profile


class _Store:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.requests = [
            _request(OTHER, DANA, HAWAII, "2026-11-25T17:00:00Z", coverage_id=None, note="Choose a plan."),
            _request(
                EXPIRED,
                ALEX,
                MAINE,
                "2026-11-25T17:30:00Z",
                status="expired",
                procedures=[_line(1, "99213", reason=REASON)],
                coverage_id=None,
            ),
            _request(PENDING, ALEX, MAINE, "2026-11-25T18:00:00Z"),
            _request(QUEUE, BLAKE, MAINE, "2026-11-25T18:01:00Z"),
            _request(ASSIGNED, CASEY, MAINE, "2026-11-25T18:02:00Z"),
            _request(
                DECIDED,
                ALEX,
                MAINE,
                "2026-11-25T18:03:00Z",
                status="partial",
                procedures=[_line(1, "99213", "approved"), _line(2, "72148", "denied", REASON)],
                reviewed_by=NURSE,
                reviewed_at="2026-11-25T18:20:00Z",
            ),
        ]
        self.workflows = [
            {"request_id": OTHER, "assigned_to": None, "assigned_date": None, "steps": []},
            {"request_id": EXPIRED, "assigned_to": None, "assigned_date": None, "steps": []},
            {"request_id": PENDING, "assigned_to": None, "assigned_date": None, "steps": []},
            {"request_id": QUEUE, "assigned_to": None, "assigned_date": None, "steps": []},
            {
                "request_id": ASSIGNED,
                "assigned_to": NURSE,
                "assigned_date": "2026-11-25T18:10:00Z",
                "steps": [],
            },
            {
                "request_id": DECIDED,
                "assigned_to": NURSE,
                "assigned_date": "2026-11-25T18:10:00Z",
                "steps": [
                    {
                        "action": "submitted",
                        "actor_kind": "user",
                        "actor_user_id": MAINE,
                        "at": "2026-11-25T18:00:00Z",
                        "assigned_to": None,
                        "outcome": None,
                    },
                    {
                        "action": "picked_up",
                        "actor_kind": "user",
                        "actor_user_id": NURSE,
                        "at": "2026-11-25T18:10:00Z",
                        "assigned_to": NURSE,
                        "outcome": None,
                    },
                    {
                        "action": "decided",
                        "actor_kind": "user",
                        "actor_user_id": NURSE,
                        "at": "2026-11-25T18:20:00Z",
                        "assigned_to": NURSE,
                        "outcome": "partial",
                        "procedures": [
                            {"line_number": 1, "decision": "approved"},
                            {"line_number": 2, "decision": "denied", "denial_reason": REASON},
                        ],
                    },
                ],
            },
        ]
        self.users = [
            {"id": ALEX, "name": "Alex Rivera", "practice_name": None},
            {"id": BLAKE, "name": "Blake Quinn", "practice_name": None},
            {"id": CASEY, "name": "Casey Morgan", "practice_name": None},
            {"id": DANA, "name": "Dana Cho", "practice_name": None},
            {"id": MAINE, "name": "Maine Orthopedics", "practice_name": "Maine Orthopedics"},
            {"id": HAWAII, "name": "Hawaii Clinic", "practice_name": "Hawaii Clinic"},
            {"id": NURSE, "name": "North Clinic", "practice_name": None},
            {"id": PHYSICIAN, "name": "River Physicians", "practice_name": None},
            {"id": ADMIN, "name": "Operations", "practice_name": None},
        ]
        self.plans = [{"coverage_id": PRIMARY, "health_plan_id": "OXB-1001"}]

    def select(self, body: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(body)
        tables = {
            "requests": self.requests,
            "request_workflows": self.workflows,
            "users": self.users,
            "patient_health_coverage": self.plans,
        }
        matched = [row for row in tables[body["table"]] if _match(row, body.get("filters", []))]
        order = body.get("order_by") or []
        if order:
            matched = sorted(matched, key=lambda row: tuple(row.get(item["column"]) or "" for item in order))
        offset = body.get("offset", 0)
        return {"rows": [dict(row) for row in matched[offset : offset + body["limit"]]]}


def _match(row: dict[str, Any], filters: list[dict[str, Any]]) -> bool:
    for item in filters:
        value = row.get(item["column"])
        if item["op"] == "eq" and value != item["value"]:
            return False
        if item["op"] == "in" and value not in item["value"]:
            return False
        if item["op"] == "is_null" and value is not None:
            return False
    return True


def _call(
    app: App,
    path: str = "/v1/authorizations",
    *,
    query: str = "",
    authorization: str | None = f"Bearer {TOKEN}",
    method: str = "GET",
) -> tuple[int, Any]:
    environ: dict[str, Any] = {
        "REQUEST_METHOD": method,
        "PATH_INFO": path,
        "QUERY_STRING": query,
        "CONTENT_LENGTH": "0",
        "wsgi.input": io.BytesIO(b""),
    }
    if authorization is not None:
        environ["HTTP_AUTHORIZATION"] = authorization
    captured: dict[str, str] = {}

    def start_response(status: str, _headers: list[tuple[str, str]]) -> None:
        captured["status"] = status

    payload = b"".join(app(environ, start_response))
    return int(captured["status"].split()[0]), json.loads(payload)


class ViewTest(unittest.TestCase):
    def _app(self, profile: dict[str, Any]) -> tuple[App, _Sessions, _Store]:
        sessions = _Sessions(profile)
        store = _Store()
        return App(store, sessions), sessions, store  # type: ignore[arg-type]

    def test_a_member_sees_only_their_requests_and_not_the_note_or_the_reason(self) -> None:
        app, _sessions, _store = self._app(_profile(ALEX, ["view_own_requests"]))
        status, body = _call(app)
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["requests"]], [EXPIRED, PENDING, DECIDED])
        pending = body["requests"][1]
        self.assertEqual(set(pending), {"id", "date_of_service", "diagnosis", "approval_status", "procedures"})
        self.assertEqual(pending["procedures"][0]["decision"], "pending")
        self.assertNotIn("denial_reason", pending["procedures"][0])
        decided = body["requests"][2]
        self.assertEqual(decided["procedures"][1]["decision"], "denied")
        self.assertNotIn("denial_reason", decided["procedures"][1])
        encoded = json.dumps(body)
        self.assertNotIn(NOTE, encoded)
        self.assertNotIn(REASON, encoded)
        self.assertNotIn("events", encoded)

        ignored, ignored_body = _call(app, query=f"patient_id={BLAKE}&queue=unassigned&assigned_to=me")
        self.assertEqual(ignored, 200)
        self.assertEqual([item["id"] for item in ignored_body["requests"]], [EXPIRED, PENDING, DECIDED])

    def test_a_hidden_request_and_an_unknown_id_are_the_same_404(self) -> None:
        app, _sessions, _store = self._app(
            _profile(MAINE, ["view_practice_requests", "view_clinical_note"], practice_name="Maine Orthopedics")
        )
        hidden, hidden_body = _call(app, f"/v1/authorizations/{OTHER}")
        missing, missing_body = _call(app, "/v1/authorizations/00000000-0000-4000-8000-000000000000")
        malformed, malformed_body = _call(app, "/v1/authorizations/not-an-id")
        self.assertEqual(hidden, 404)
        self.assertEqual(hidden_body, missing_body)
        self.assertEqual(malformed_body, missing_body)
        self.assertEqual(missing_body["error"]["code"], "not_found")
        self.assertEqual(missing_body["error"]["message"], "This request was not found.")
        self.assertNotIn(NOTE, json.dumps(hidden_body))
        self.assertNotIn("Dana Cho", json.dumps(hidden_body))

    def test_auth_is_checked_before_the_query_and_a_caller_without_a_view_permission_is_403(self) -> None:
        app, sessions, store = self._app(_profile(MAINE, ["submit_request"], practice_name="Maine Orthopedics"))
        missing, missing_body = _call(app, query="limit=nope", authorization=None)
        self.assertEqual(missing, 401)
        self.assertEqual(missing_body["error"]["code"], "session_invalid")
        self.assertEqual(sessions.tokens, [])
        self.assertEqual(store.calls, [])
        refused, refused_body = _call(app, query="limit=nope")
        self.assertEqual(refused, 403)
        self.assertEqual(refused_body["error"]["message"], "You cannot view a request.")
        self.assertEqual(store.calls, [])
        sessions.error = ApolloError(403, "account_disabled", "This account is disabled.")
        disabled, disabled_body = _call(app)
        self.assertEqual(disabled, 403)
        self.assertEqual(disabled_body["error"]["code"], "account_disabled")

    def test_an_officer_sees_the_practice_projection_and_a_removed_plan_leaves_a_null_id(self) -> None:
        app, _sessions, store = self._app(
            _profile(
                MAINE,
                ["submit_request", "view_practice_requests", "view_clinical_note"],
                practice_name="Maine Orthopedics",
                patient_ids=[ALEX, BLAKE],
            )
        )
        status, body = _call(app, query="practice_name=Hawaii+Clinic")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["requests"]], [EXPIRED, PENDING, QUEUE, ASSIGNED, DECIDED])
        pending = next(item for item in body["requests"] if item["id"] == PENDING)
        self.assertEqual(pending["health_plan_id"], "OXB-1001")
        self.assertIsNone(pending["coverage_note"])
        self.assertEqual(pending["patient_name"], "Alex Rivera")
        self.assertEqual(pending["practice_name"], "Maine Orthopedics")
        self.assertEqual(pending["requester_notes"], NOTE)
        self.assertNotIn("assigned_to", pending)
        self.assertNotIn("denial_reason", pending["procedures"][0])
        self.assertNotIn("events", pending)
        expired = next(item for item in body["requests"] if item["id"] == EXPIRED)
        self.assertEqual(expired["procedures"][0]["decision"], "pending")
        self.assertNotIn("denial_reason", expired["procedures"][0])
        self.assertNotIn(REASON, json.dumps(expired))

        store.plans.clear()
        again, again_body = _call(app, f"/v1/authorizations/{PENDING}")
        self.assertEqual(again, 200)
        self.assertIsNone(again_body["health_plan_id"])
        self.assertEqual(again_body["requester_notes"], NOTE)
        self.assertNotIn("events", again_body)

    def test_a_reviewer_sees_the_queue_the_assignment_and_the_decision_but_not_events(self) -> None:
        app, _sessions, _store = self._app(
            _profile(NURSE, ["view_queue", "view_assigned", "view_clinical_note", "view_denial_reason"], patient_ids=[])
        )
        status, body = _call(app)
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["requests"]], [OTHER, PENDING, QUEUE, ASSIGNED, DECIDED])
        decided = body["requests"][-1]
        self.assertEqual(decided["assigned_to"], NURSE)
        self.assertEqual(decided["last_reviewed_by"], NURSE)
        self.assertIsNone(decided["procedures"][0]["denial_reason"])
        self.assertEqual(decided["procedures"][1]["denial_reason"], REASON)
        self.assertNotIn("events", decided)
        pending = next(item for item in body["requests"] if item["id"] == PENDING)
        self.assertNotIn("denial_reason", pending["procedures"][0])
        self.assertIsNone(pending["assigned_to"])

        queued, queued_body = _call(app, query="queue=unassigned")
        self.assertEqual([item["id"] for item in queued_body["requests"]], [OTHER, PENDING, QUEUE])
        mine, mine_body = _call(app, query="assigned_to=me")
        self.assertEqual([item["id"] for item in mine_body["requests"]], [ASSIGNED, DECIDED])
        self.assertEqual(queued, 200)
        self.assertEqual(mine, 200)

        physician, _sessions_b, _store_b = self._app(
            _profile(
                PHYSICIAN,
                ["view_queue", "view_assigned", "view_clinical_note", "view_denial_reason"],
                patient_ids=[BLAKE],
            )
        )
        _status, physician_body = _call(physician)
        self.assertEqual([item["id"] for item in physician_body["requests"]], [OTHER, PENDING])

    def test_an_admin_list_omits_events_and_one_request_includes_them(self) -> None:
        app, _sessions, _store = self._app(
            _profile(
                ADMIN,
                [
                    "reassign_request",
                    "view_all",
                    "view_clinical_note",
                    "view_denial_reason",
                    "view_audit",
                    "manage_permissions",
                ],
            )
        )
        status, body = _call(app, query="limit=1&offset=1")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in body["requests"]], [EXPIRED])
        self.assertNotIn("events", body["requests"][0])
        self.assertEqual(body["requests"][0]["procedures"][0]["decision"], "pending")
        self.assertNotIn(REASON, json.dumps(body))

        one, one_body = _call(app, f"/v1/authorizations/{DECIDED}")
        self.assertEqual(one, 200)
        self.assertEqual(one_body["approval_status"], "partial")
        self.assertEqual(one_body["procedures"][1]["denial_reason"], REASON)
        self.assertEqual([event["action"] for event in one_body["events"]], ["submitted", "picked_up", "decided"])
        self.assertNotIn("denial_reason", one_body["events"][2]["procedures"][0])
        self.assertEqual(one_body["events"][2]["procedures"][1]["denial_reason"], REASON)
        self.assertEqual(one_body["events"][2]["outcome"], "partial")

        narrowed, narrowed_body = _call(app, query="practice_name=Hawaii+Clinic&approval_status=pending")
        self.assertEqual([item["id"] for item in narrowed_body["requests"]], [OTHER])
        self.assertEqual(narrowed, 200)

    def test_a_bad_query_is_400_and_does_not_read_gaia(self) -> None:
        app, _sessions, store = self._app(_profile(ALEX, ["view_own_requests"]))
        status, body = _call(app, query="limit=201")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "invalid_query")
        self.assertEqual(body["error"]["message"], "Enter a limit from 1 through 200.")
        self.assertEqual(store.calls, [])
        status, body = _call(app, query="approval_status=rejected")
        self.assertEqual(body["error"]["message"], "approval_status must be pending, approved, denied, partial, or expired.")
        status, body = _call(app, query="queue=mine")
        self.assertEqual(body["error"]["message"], "queue must be unassigned.")
        status, body = _call(app, query="assigned_to=someone")
        self.assertEqual(body["error"]["message"], "assigned_to must be me.")
        status, body = _call(app, query="patient_id=alex")
        self.assertEqual(body["error"]["message"], "Enter a patient.")
        status, body = _call(app, query="limit=1&limit=2")
        self.assertEqual(body["error"]["message"], "Send limit once.")
        self.assertEqual(store.calls, [])

    def test_the_log_records_the_code_and_not_the_note_or_the_reason(self) -> None:
        handler = _Capture()
        log = logging.getLogger("milo.http")
        log.setLevel(logging.INFO)
        log.addHandler(handler)
        self.addCleanup(log.removeHandler, handler)
        app, _sessions, _store = self._app(
            _profile(NURSE, ["view_queue", "view_assigned", "view_clinical_note", "view_denial_reason"], patient_ids=[])
        )
        status, body = _call(app, f"/v1/authorizations/{DECIDED}")
        self.assertEqual(status, 200)
        self.assertIn(REASON, json.dumps(body))
        logged = "\n".join(handler.messages)
        self.assertIn(f"GET /v1/authorizations/{DECIDED} 200", logged)
        self.assertNotIn(TOKEN, logged)
        self.assertNotIn(NOTE, logged)
        self.assertNotIn(REASON, logged)
        self.assertNotIn("Alex Rivera", logged)

    def test_another_method_or_a_deeper_path_is_not_a_view(self) -> None:
        app, sessions, store = self._app(_profile(ALEX, ["view_own_requests"]))
        status, body = _call(app, f"/v1/authorizations/{PENDING}", method="PUT")
        self.assertEqual(status, 405)
        self.assertEqual(body["error"]["code"], "method_not_allowed")
        missing, missing_body = _call(app, f"/v1/authorizations/{PENDING}/actions")
        self.assertEqual(missing, 404)
        self.assertEqual(missing_body["error"]["message"], "The route does not exist.")
        self.assertEqual(sessions.tokens, [])
        self.assertEqual(store.calls, [])

    def test_gaia_failure_is_500(self) -> None:
        app, _sessions, store = self._app(_profile(ALEX, ["view_own_requests"]))

        def fail(_body: dict[str, Any]) -> dict[str, Any]:
            raise GaiaError(0, "gaia_unavailable", "Gaia is not reachable.")

        store.select = fail  # type: ignore[method-assign]
        status, body = _call(app)
        self.assertEqual(status, 500)
        self.assertEqual(body["error"]["code"], "internal_error")
        self.assertNotIn(TOKEN, json.dumps(body))


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())
