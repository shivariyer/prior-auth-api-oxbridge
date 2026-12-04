"""Read authorization requests in the caller's projection.

A list is ``{"requests": [...]}``. One id is that request, or 404 when it is
missing or outside the caller's scope, with the same body either way. A
filter that would show more than that scope is ignored. ``events`` are
returned only for one request, and only when the caller holds ``view_audit``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

from gaia.client import GaiaClient

from milo.apollo import ApolloClient
from milo.common import _PAGE, _UUID, _calendar_date, _caller, _lower, _select, _text
from milo.errors import failure

_SCOPE = frozenset(
    {
        "view_own_requests",
        "view_practice_requests",
        "view_queue",
        "view_assigned",
        "view_all",
    }
)
_OFFICE = _SCOPE - {"view_own_requests"} | {"view_clinical_note", "view_denial_reason", "view_audit"}
_ASSIGNMENT = frozenset({"view_queue", "view_assigned", "view_denial_reason", "view_audit"})
_STATUSES = frozenset({"pending", "approved", "denied", "partial", "expired"})
_QUERY_FIELDS = frozenset(
    {"approval_status", "patient_id", "practice_name", "queue", "assigned_to", "limit", "offset"}
)
_FIELD_NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_REQUEST_COLUMNS = [
    "id",
    "patient_id",
    "requester_id",
    "procedures",
    "diagnosis",
    "date_of_service",
    "coverage_id",
    "coverage_note",
    "requester_notes",
    "approval_status",
    "last_reviewed_by",
    "last_reviewed_at",
    "created_at",
]
_WORKFLOW_COLUMNS = ["request_id", "assigned_to", "assigned_date", "steps"]
_ORDER = [{"column": "created_at", "dir": "asc"}, {"column": "id", "dir": "asc"}]
_NOT_FOUND = "This request was not found."


@dataclass(frozen=True)
class _Query:
    """List filters that survived shape checks. Scope decides which ones apply."""

    approval_status: str | None
    patient_id: str | None
    practice_name: str | None
    queue: bool
    assigned_to_me: bool
    limit: int
    offset: int


def view_request(
    gaia: GaiaClient,
    apollo: ApolloClient,
    authorization: str | None,
    request_id: str | None,
    query: str,
) -> tuple[int, dict[str, Any]]:
    """Return one request, or a page of requests, in the caller's projection.

    The session is checked before the query, so a missing session is 401 even
    when a filter is malformed. A caller with none of the view permissions is
    403, and Gaia is not called.
    """
    caller = _caller(apollo, authorization)
    if isinstance(caller, tuple):
        return caller
    permissions = set(caller["permissions"])
    if permissions.isdisjoint(_SCOPE):
        return failure(403, "permission_denied", "You cannot view a request.")
    parsed = _query(query)
    if isinstance(parsed, tuple):
        return parsed
    if request_id is None:
        return _list(gaia, caller, permissions, parsed)
    return _one(gaia, caller, permissions, request_id)


def _query(raw: str) -> _Query | tuple[int, dict[str, Any]]:
    """The list query, or 400 when a value is not one of the documented shapes.

    An unknown parameter is refused here. Whether a well-formed filter applies
    depends on the caller's scope and is decided later.
    """
    try:
        pairs = parse_qsl(raw, keep_blank_values=True)
    except ValueError:
        return failure(400, "invalid_query", "The query could not be read.")
    seen: dict[str, str] = {}
    for key, value in pairs:
        if key not in _QUERY_FIELDS:
            return failure(400, "invalid_query", _unexpected(key))
        if key in seen:
            return failure(400, "invalid_query", f"Send {key} once.")
        seen[key] = value
    status = seen.get("approval_status")
    if status is not None and status not in _STATUSES:
        return failure(400, "invalid_query", "approval_status must be pending, approved, denied, partial, or expired.")
    patient_id = None
    if "patient_id" in seen:
        patient_id = seen["patient_id"].strip().lower()
        if _UUID.fullmatch(patient_id) is None:
            return failure(400, "invalid_query", "Enter a patient.")
    practice_name = _text(seen["practice_name"]) if "practice_name" in seen else None
    if "queue" in seen and seen["queue"] != "unassigned":
        return failure(400, "invalid_query", "queue must be unassigned.")
    if "assigned_to" in seen and seen["assigned_to"] != "me":
        return failure(400, "invalid_query", "assigned_to must be me.")
    limit = _bounded(seen.get("limit"), default=50, low=1, high=200, message="Enter a limit from 1 through 200.")
    if isinstance(limit, tuple):
        return limit
    offset = _bounded(seen.get("offset"), default=0, low=0, high=None, message="Enter an offset of zero or more.")
    if isinstance(offset, tuple):
        return offset
    return _Query(
        approval_status=status,
        patient_id=patient_id,
        practice_name=practice_name,
        queue="queue" in seen,
        assigned_to_me="assigned_to" in seen,
        limit=limit,
        offset=offset,
    )


def _list(
    gaia: GaiaClient,
    caller: dict[str, Any],
    permissions: set[str],
    query: _Query,
) -> tuple[int, dict[str, Any]]:
    """One page, oldest ``created_at`` first and then ``id``.

    ``view_all``, a member's own rows, and one practice can be limited in
    Gaia. A reviewer's queue is the union of three sets, which Gaia cannot
    express, so those rows are filtered here and then paged.
    """
    patients = _patients(caller)
    if isinstance(patients, tuple):
        return patients
    use_patient = _use_patient(permissions, caller, query.patient_id)
    use_practice = _use_practice(permissions, caller, query.practice_name)
    use_queue = query.queue and ("view_queue" in permissions or "view_all" in permissions)
    use_assigned = query.assigned_to_me and ("view_assigned" in permissions or "view_all" in permissions)
    pushed = _pushed_filters(
        gaia, permissions, caller, query, use_patient, use_practice, use_queue, use_assigned
    )
    if isinstance(pushed, tuple):
        return pushed
    if pushed is not None:
        rows = _select(
            gaia, "requests", _REQUEST_COLUMNS, pushed, limit=query.limit, offset=query.offset, order_by=_ORDER
        )
        if isinstance(rows, tuple):
            return rows
    else:
        rows = _scan(gaia, caller, permissions, patients, query, use_patient, use_practice, use_queue, use_assigned)
        if isinstance(rows, tuple):
            return rows
    shown = _project_page(gaia, rows, permissions, events=False)
    if isinstance(shown, tuple):
        return shown
    return 200, {"requests": shown}


def _one(
    gaia: GaiaClient,
    caller: dict[str, Any],
    permissions: set[str],
    request_id: str,
) -> tuple[int, dict[str, Any]]:
    """One request. An id the caller must not see uses the same 404 as a missing id."""
    if _UUID.fullmatch(request_id.strip().lower()) is None:
        return failure(404, "not_found", _NOT_FOUND)
    rows = _select(
        gaia,
        "requests",
        _REQUEST_COLUMNS,
        [{"column": "id", "op": "eq", "value": request_id.strip().lower()}],
        limit=1,
    )
    if isinstance(rows, tuple):
        return rows
    if len(rows) != 1:
        return failure(404, "not_found", _NOT_FOUND)
    patients = _patients(caller) if "view_queue" in permissions and "view_all" not in permissions else set()
    if isinstance(patients, tuple):
        return patients
    row = rows[0]
    workflow = _workflow(gaia, row.get("id"), with_steps="view_audit" in permissions)
    if isinstance(workflow, tuple):
        return workflow
    practice = _requester_practice(gaia, row.get("requester_id"))
    if isinstance(practice, tuple):
        return practice
    if not _visible(row, workflow, caller, permissions, patients, practice):
        return failure(404, "not_found", _NOT_FOUND)
    shown = _project_page(gaia, [row], permissions, events="view_audit" in permissions, workflows=_workflow_map(row, workflow))
    if isinstance(shown, tuple):
        return shown
    return 200, shown[0]


def _pushed_filters(
    gaia: GaiaClient,
    permissions: set[str],
    caller: dict[str, Any],
    query: _Query,
    use_patient: bool,
    use_practice: str | None,
    use_queue: bool,
    use_assigned: bool,
) -> list[dict[str, Any]] | None | tuple[int, dict[str, Any]]:
    """Gaia filters that already are the caller's page, or ``None`` when Milo must filter.

    ``None`` is not an error. An error tuple means the practice lookup failed.
    An empty ``in`` list is how a practice with no accounts matches nothing.
    """
    if use_queue or use_assigned:
        return None
    filters: list[dict[str, Any]] = []
    if query.approval_status is not None:
        filters.append({"column": "approval_status", "op": "eq", "value": query.approval_status})
    if use_patient and query.patient_id is not None:
        filters.append({"column": "patient_id", "op": "eq", "value": query.patient_id})
    scopes = permissions & _SCOPE
    if "view_all" in permissions:
        if use_practice is not None:
            requesters = _practice_ids(gaia, use_practice)
            if isinstance(requesters, tuple):
                return requesters
            filters.append({"column": "requester_id", "op": "in", "value": requesters})
        return filters
    if scopes == {"view_own_requests"}:
        filters.append({"column": "patient_id", "op": "eq", "value": caller["user_id"]})
        return filters
    if scopes == {"view_practice_requests"}:
        practice = _text(caller.get("practice_name"))
        if practice is None:
            return [{"column": "requester_id", "op": "in", "value": []}]
        requesters = _practice_ids(gaia, practice)
        if isinstance(requesters, tuple):
            return requesters
        filters.append({"column": "requester_id", "op": "in", "value": requesters})
        return filters
    return None


def _practice_ids(gaia: GaiaClient, practice: str) -> list[str] | tuple[int, dict[str, Any]]:
    """Account ids whose current practice name is ``practice``."""
    ids: list[str] = []
    offset = 0
    while True:
        page = _select(
            gaia,
            "users",
            ["id"],
            [{"column": "practice_name", "op": "eq", "value": practice}],
            limit=_PAGE,
            offset=offset,
        )
        if isinstance(page, tuple):
            return page
        for row in page:
            user_id = _lower(row.get("id"))
            if user_id is not None:
                ids.append(user_id)
        if len(page) < _PAGE:
            return ids
        offset += _PAGE


def _scan(
    gaia: GaiaClient,
    caller: dict[str, Any],
    permissions: set[str],
    patients: set[str],
    query: _Query,
    use_patient: bool,
    use_practice: str | None,
    use_queue: bool,
    use_assigned: bool,
) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Every visible row, oldest first, after filters that narrow the scope."""
    filters: list[dict[str, Any]] = []
    if query.approval_status is not None:
        filters.append({"column": "approval_status", "op": "eq", "value": query.approval_status})
    if use_patient and query.patient_id is not None:
        filters.append({"column": "patient_id", "op": "eq", "value": query.patient_id})
    rows = _collect(gaia, filters)
    if isinstance(rows, tuple):
        return rows
    practices = _practices(gaia, rows)
    if isinstance(practices, tuple):
        return practices
    workflows = _workflows(gaia, [row.get("id") for row in rows], with_steps=False)
    if isinstance(workflows, tuple):
        return workflows
    kept: list[dict[str, Any]] = []
    for row in rows:
        requester_id = _lower(row.get("requester_id"))
        practice = practices.get(requester_id) if requester_id is not None else None
        workflow = workflows.get(_lower(row.get("id")) or "")
        if not _visible(row, workflow, caller, permissions, patients, practice):
            continue
        if not _narrow(row, workflow, caller, query, use_patient, use_practice, use_queue, use_assigned, practice):
            continue
        kept.append(row)
    kept.sort(key=lambda row: (_stamp_key(row.get("created_at")), _lower(row.get("id")) or ""))
    return kept[query.offset : query.offset + query.limit]


def _visible(
    row: dict[str, Any],
    workflow: dict[str, Any] | None,
    caller: dict[str, Any],
    permissions: set[str],
    patients: set[str],
    practice: str | None,
) -> bool:
    """Whether this caller may know the request exists.

    ``view_all`` sees every row. A reviewer also sees a pending unassigned
    request whose patient is not on that reviewer's list, a request assigned
    to them, and a request they decided.
    """
    if "view_all" in permissions:
        return True
    patient_id = _lower(row.get("patient_id"))
    if "view_own_requests" in permissions and patient_id == caller["user_id"]:
        return True
    caller_practice = _text(caller.get("practice_name"))
    if "view_practice_requests" in permissions and caller_practice is not None and practice == caller_practice:
        return True
    assigned = _assigned(workflow)
    if (
        "view_queue" in permissions
        and row.get("approval_status") == "pending"
        and assigned is None
        and patient_id is not None
        and patient_id not in patients
    ):
        return True
    if "view_assigned" in permissions and assigned == caller["user_id"]:
        return True
    reviewed = _lower(row.get("last_reviewed_by"))
    return "view_assigned" in permissions and reviewed == caller["user_id"]


def _narrow(
    row: dict[str, Any],
    workflow: dict[str, Any] | None,
    caller: dict[str, Any],
    query: _Query,
    use_patient: bool,
    use_practice: str | None,
    use_queue: bool,
    use_assigned: bool,
    practice: str | None,
) -> bool:
    """Filters that stay inside the scope. Status was already applied in Gaia when set."""
    if use_patient and _lower(row.get("patient_id")) != query.patient_id:
        return False
    if use_practice is not None and practice != use_practice:
        return False
    assigned = _assigned(workflow)
    if use_queue and not (row.get("approval_status") == "pending" and assigned is None):
        return False
    if use_assigned and assigned != caller["user_id"]:
        return False
    return True


def _use_patient(permissions: set[str], caller: dict[str, Any], patient_id: str | None) -> bool:
    """A member may pass only their own id. Any other patient filter is ignored."""
    if patient_id is None:
        return False
    if permissions & {"view_all", "view_practice_requests", "view_queue", "view_assigned"}:
        return True
    return "view_own_requests" in permissions and patient_id == caller["user_id"]


def _use_practice(permissions: set[str], caller: dict[str, Any], practice_name: str | None) -> str | None:
    """The practice to require, or ``None`` when the filter is absent or ignored.

    An officer may pass only their own practice. Passing another practice would
    show more than that office, so the filter is ignored and the office's own
    requests stay.
    """
    if practice_name is None:
        return None
    if permissions & {"view_all", "view_queue", "view_assigned"}:
        return practice_name
    if "view_practice_requests" in permissions and practice_name == _text(caller.get("practice_name")):
        return practice_name
    return None


def _project_page(
    gaia: GaiaClient,
    rows: list[dict[str, Any]],
    permissions: set[str],
    *,
    events: bool,
    workflows: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """The projection for these rows. Names and plan ids are read, not stored on the request."""
    show_office = not permissions.isdisjoint(_OFFICE)
    show_assignment = not permissions.isdisjoint(_ASSIGNMENT)
    show_notes = "view_clinical_note" in permissions
    show_denial = "view_denial_reason" in permissions
    if workflows is None and (show_assignment or events):
        workflows = _workflows(gaia, [row.get("id") for row in rows], with_steps=events)
        if isinstance(workflows, tuple):
            return workflows
    workflows = {} if workflows is None else workflows
    accounts: dict[str, dict[str, Any]] = {}
    plans: dict[str, str] = {}
    if show_office:
        needed = []
        for row in rows:
            needed.append(row.get("patient_id"))
            needed.append(row.get("requester_id"))
        accounts = _accounts(gaia, needed)
        if isinstance(accounts, tuple):
            return accounts
        plans = _plan_ids(gaia, [row.get("coverage_id") for row in rows])
        if isinstance(plans, tuple):
            return plans
    shown: list[dict[str, Any]] = []
    for row in rows:
        projected = _project_row(
            row,
            workflows.get(_lower(row.get("id")) or ""),
            accounts,
            plans,
            show_office=show_office,
            show_notes=show_notes,
            show_assignment=show_assignment,
            show_denial=show_denial,
            events=events,
        )
        if isinstance(projected, tuple):
            return projected
        shown.append(projected)
    return shown


def _project_row(
    row: dict[str, Any],
    workflow: dict[str, Any] | None,
    accounts: dict[str, dict[str, Any]],
    plans: dict[str, str],
    *,
    show_office: bool,
    show_notes: bool,
    show_assignment: bool,
    show_denial: bool,
    events: bool,
) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    """One body. Pending and expired lines are pending, and their denial reasons are absent."""
    service_date = _calendar_date(row.get("date_of_service"))
    status = row.get("approval_status")
    procedures = row.get("procedures")
    if service_date is None or not isinstance(status, str) or not isinstance(procedures, list):
        return failure(500, "internal_error", "The request could not be completed.")
    lines = _lines(procedures, status, show_denial)
    if isinstance(lines, tuple):
        return lines
    body: dict[str, Any] = {
        "id": row.get("id"),
        "date_of_service": service_date.isoformat(),
        "diagnosis": row.get("diagnosis"),
        "approval_status": status,
        "procedures": lines,
    }
    if not show_office:
        return body
    patient_id = _lower(row.get("patient_id"))
    requester_id = _lower(row.get("requester_id"))
    patient = accounts.get(patient_id or "")
    requester = accounts.get(requester_id or "")
    if patient is None or requester is None or not isinstance(patient.get("name"), str):
        return failure(500, "internal_error", "The request could not be completed.")
    coverage_id = row.get("coverage_id")
    if coverage_id is not None and not isinstance(coverage_id, str):
        return failure(500, "internal_error", "The request could not be completed.")
    note = row.get("coverage_note")
    if note is not None and not isinstance(note, str):
        return failure(500, "internal_error", "The request could not be completed.")
    practice_name = requester.get("practice_name")
    if practice_name is not None and not isinstance(practice_name, str):
        return failure(500, "internal_error", "The request could not be completed.")
    body.update(
        {
            "patient_id": patient_id,
            "health_plan_id": None if coverage_id is None else plans.get(coverage_id.lower()),
            "coverage_note": note,
            "patient_name": patient["name"],
            "practice_name": practice_name,
            "requester_notes": row.get("requester_notes") if show_notes else None,
            "created_at": row.get("created_at"),
        }
    )
    if not isinstance(body["created_at"], str):
        return failure(500, "internal_error", "The request could not be completed.")
    if not show_notes:
        body.pop("requester_notes")
    if not show_assignment and not events:
        return body
    if workflow is None:
        return failure(500, "internal_error", "The request could not be completed.")
    if show_assignment:
        body["assigned_to"] = _lower(workflow.get("assigned_to"))
        body["assigned_date"] = workflow.get("assigned_date")
        body["last_reviewed_by"] = _lower(row.get("last_reviewed_by"))
        body["last_reviewed_at"] = row.get("last_reviewed_at")
    if events:
        projected = _events(workflow.get("steps"), show_denial)
        if isinstance(projected, tuple):
            return projected
        body["events"] = projected
    return body


def _lines(
    procedures: list[Any],
    status: str,
    show_denial: bool,
) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Procedure lines for this status. A denial reason is included only with ``view_denial_reason``."""
    pending = status in ("pending", "expired")
    shown: list[dict[str, Any]] = []
    for line in procedures:
        if not isinstance(line, dict):
            return failure(500, "internal_error", "The request could not be completed.")
        item = {
            "line_number": line.get("line_number"),
            "code": line.get("code"),
            "code_system": line.get("code_system"),
            "units": line.get("units"),
            "decision": "pending" if pending else line.get("decision"),
        }
        if show_denial and not pending:
            item["denial_reason"] = line.get("denial_reason")
        shown.append(item)
    return shown


def _events(steps: object, show_denial: bool) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Workflow steps, oldest first. A decided line includes a denial reason only when one was stored."""
    if not isinstance(steps, list):
        return failure(500, "internal_error", "The request could not be completed.")
    events: list[dict[str, Any]] = []
    for step in steps:
        if not isinstance(step, dict):
            return failure(500, "internal_error", "The request could not be completed.")
        event: dict[str, Any] = {
            "action": step.get("action"),
            "actor_kind": step.get("actor_kind"),
            "actor_user_id": step.get("actor_user_id"),
            "at": step.get("at"),
            "assigned_to": step.get("assigned_to"),
            "outcome": step.get("outcome"),
        }
        if step.get("action") == "decided" and isinstance(step.get("procedures"), list):
            procedures = _event_procedures(step["procedures"], show_denial)
            if isinstance(procedures, tuple):
                return procedures
            event["procedures"] = procedures
        events.append(event)
    return events


def _event_procedures(
    procedures: list[Any],
    show_denial: bool,
) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Decided lines on an audit step. An approved line has no denial reason."""
    shown: list[dict[str, Any]] = []
    for line in procedures:
        if not isinstance(line, dict):
            return failure(500, "internal_error", "The request could not be completed.")
        item: dict[str, Any] = {"line_number": line.get("line_number"), "decision": line.get("decision")}
        reason = line.get("denial_reason")
        if show_denial and isinstance(reason, str) and reason != "":
            item["denial_reason"] = reason
        shown.append(item)
    return shown


def _patients(caller: dict[str, Any]) -> set[str] | tuple[int, dict[str, Any]]:
    """The reviewer's patient list, lowercased. Other callers get an empty set.

    A reviewer with no list at all is 500. An empty list is a real list: every
    pending unassigned request is outside it.
    """
    if "view_queue" not in caller["permissions"] or "view_all" in caller["permissions"]:
        return set()
    patient_ids = caller.get("patient_ids")
    if not isinstance(patient_ids, list):
        return failure(500, "internal_error", "This account has no patient list.")
    valid = all(
        isinstance(patient_id, str) and _UUID.fullmatch(patient_id.strip().lower()) is not None
        for patient_id in patient_ids
    )
    if not valid:
        return failure(500, "internal_error", "A patient id on this account is not valid.")
    return {patient_id.strip().lower() for patient_id in patient_ids}


def _collect(gaia: GaiaClient, filters: list[dict[str, Any]]) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Every request matching ``filters``, paging Gaia at its maximum page size."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = _select(gaia, "requests", _REQUEST_COLUMNS, filters, limit=_PAGE, offset=offset, order_by=_ORDER)
        if isinstance(page, tuple):
            return page
        rows.extend(page)
        if len(page) < _PAGE:
            return rows
        offset += _PAGE


def _workflows(
    gaia: GaiaClient,
    request_ids: list[Any],
    *,
    with_steps: bool,
) -> dict[str, dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Workflow rows keyed by request id. ``reviewer_notes`` are not read.

    Steps are read only when the caller is going to see ``events``.
    """
    columns = _WORKFLOW_COLUMNS if with_steps else ["request_id", "assigned_to", "assigned_date"]
    return _indexed(gaia, "request_workflows", "request_id", request_ids, columns)


def _accounts(
    gaia: GaiaClient,
    user_ids: list[Any],
) -> dict[str, dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Account name and practice, keyed by user id."""
    return _indexed(gaia, "users", "id", user_ids, ["id", "name", "practice_name"])


def _practices(gaia: GaiaClient, rows: list[dict[str, Any]]) -> dict[str, str | None] | tuple[int, dict[str, Any]]:
    """Requester id to that account's current practice name."""
    accounts = _accounts(gaia, [row.get("requester_id") for row in rows])
    if isinstance(accounts, tuple):
        return accounts
    return {user_id: _text(account.get("practice_name")) for user_id, account in accounts.items()}


def _plan_ids(gaia: GaiaClient, coverage_ids: list[Any]) -> dict[str, str] | tuple[int, dict[str, Any]]:
    """Coverage id to plan id. A coverage row that was removed is simply absent."""
    found = _indexed(gaia, "patient_health_coverage", "coverage_id", coverage_ids, ["coverage_id", "health_plan_id"])
    if isinstance(found, tuple):
        return found
    plans: dict[str, str] = {}
    for coverage_id, row in found.items():
        plan_id = row.get("health_plan_id")
        if isinstance(plan_id, str):
            plans[coverage_id] = plan_id
    return plans


def _indexed(
    gaia: GaiaClient,
    table: str,
    column: str,
    raw_ids: list[Any],
    columns: list[str],
) -> dict[str, dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Rows keyed by ``column``, reading ids in pages of 500."""
    ids: list[str] = []
    seen: set[str] = set()
    for raw in raw_ids:
        lowered = _lower(raw)
        if lowered is None or lowered in seen:
            continue
        seen.add(lowered)
        ids.append(lowered)
    found: dict[str, dict[str, Any]] = {}
    start = 0
    while start < len(ids):
        chunk = ids[start : start + _PAGE]
        start += _PAGE
        rows = _select(
            gaia,
            table,
            columns,
            [{"column": column, "op": "in", "value": chunk}],
            limit=_PAGE,
        )
        if isinstance(rows, tuple):
            return rows
        for row in rows:
            key = _lower(row.get(column))
            if key is not None:
                found[key] = row
    return found


def _workflow(
    gaia: GaiaClient,
    request_id: object,
    *,
    with_steps: bool,
) -> dict[str, Any] | None | tuple[int, dict[str, Any]]:
    """The workflow for one request. ``None`` means there is no row."""
    lowered = _lower(request_id)
    if lowered is None:
        return failure(500, "internal_error", "The request could not be completed.")
    columns = _WORKFLOW_COLUMNS if with_steps else ["request_id", "assigned_to", "assigned_date"]
    rows = _select(
        gaia,
        "request_workflows",
        columns,
        [{"column": "request_id", "op": "eq", "value": lowered}],
        limit=1,
    )
    if isinstance(rows, tuple):
        return rows
    if not rows:
        return None
    return rows[0]


def _workflow_map(row: dict[str, Any], workflow: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The single workflow keyed the way a page lookup expects."""
    if workflow is None:
        return {}
    request_id = _lower(row.get("id"))
    if request_id is None:
        return {}
    return {request_id: workflow}


def _requester_practice(gaia: GaiaClient, requester_id: object) -> str | None | tuple[int, dict[str, Any]]:
    """The requester's current practice name. A missing account is 500."""
    lowered = _lower(requester_id)
    if lowered is None:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _select(
        gaia,
        "users",
        ["practice_name"],
        [{"column": "id", "op": "eq", "value": lowered}],
        limit=1,
    )
    if isinstance(rows, tuple):
        return rows
    if len(rows) != 1:
        return failure(500, "internal_error", "The request could not be completed.")
    return _text(rows[0].get("practice_name"))


def _bounded(
    raw: str | None,
    *,
    default: int,
    low: int,
    high: int | None,
    message: str,
) -> int | tuple[int, dict[str, Any]]:
    """A whole number in range. A missing value is ``default``. The value is not echoed."""
    if raw is None:
        return default
    if not raw.isdigit() or len(raw) > 9:
        return failure(400, "invalid_query", message)
    number = int(raw)
    if number < low or (high is not None and number > high):
        return failure(400, "invalid_query", message)
    return number


def _unexpected(key: str) -> str:
    """Name an unknown query field when the name itself is short. Never include its value."""
    if _FIELD_NAME.fullmatch(key) is None:
        return "unexpected field"
    return f"unexpected field {key}"


def _assigned(workflow: dict[str, Any] | None) -> str | None:
    """The reviewer who holds the request, or ``None`` when nobody does."""
    if workflow is None:
        return None
    return _lower(workflow.get("assigned_to"))


def _stamp_key(value: object) -> str:
    """Sort key for ``created_at``. A missing stamp sorts first."""
    if not isinstance(value, str):
        return ""
    return value
