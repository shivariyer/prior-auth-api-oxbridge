"""Submit one authorization request.

The caller is the Apollo session, never a user id in the body. Every filing
problem is returned together, and nothing is written unless they all pass.
The request and its submitted step are one Gaia transaction.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from gaia.client import GaiaClient, GaiaError

from milo.apollo import ApolloClient, ApolloError
from milo.errors import failure

_FIELDS = frozenset({"patient_id", "diagnosis", "date_of_service", "requester_notes", "procedures"})
_PROCEDURE_FIELDS = frozenset({"code", "code_system", "units"})
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DIAGNOSIS = re.compile(r"^[A-Z][0-9][0-9A-Z](\.[0-9A-Z]{1,4})?$")
_CPT = re.compile(r"^[0-9]{5}$")
_HCPCS = re.compile(r"^[A-V][0-9]{4}$")
_MESSAGE = "The submission was rejected. Fix the issues listed and resubmit."
_WINDOW = timedelta(days=365)


def submit_request(
    gaia: GaiaClient,
    apollo: ApolloClient,
    authorization: str | None,
    idempotency_key: str | None,
    body: object,
    *,
    body_error: str | None,
    now: datetime,
) -> tuple[int, dict[str, Any]]:
    """File a pending request, or return every reason it was refused.

    The session and ``submit_request`` are checked before the body, so a
    missing session is 401 even when the JSON is unreadable. A stored
    idempotency key is resolved before the filing rules. Those rules are
    collected together, and the write runs only when the list is empty.
    """
    caller = _caller(apollo, authorization)
    if isinstance(caller, tuple):
        return caller
    if "submit_request" not in caller["permissions"]:
        return failure(403, "permission_denied", "You cannot submit a request.")
    office = _office(caller)
    if isinstance(office, tuple):
        return office
    caller = office
    if body_error is not None:
        return failure(400, "invalid_submission", body_error)
    parsed = _submission(body)
    if isinstance(parsed, tuple):
        return parsed
    key = _idempotency_key(idempotency_key)
    if key is not None:
        existing = _existing_request(gaia, caller["user_id"], key)
        if isinstance(existing, tuple):
            return existing
        if existing is not None:
            return _replay(gaia, caller, existing, parsed)
    issues = _issues(gaia, caller, parsed, now)
    if isinstance(issues, tuple):
        return issues
    if issues:
        return _rejected(issues)
    return _create(gaia, caller, parsed, key, now, parsed.pop("_plans"))


def _caller(apollo: ApolloClient, authorization: str | None) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    """The Apollo session for this bearer token.

    A missing token is 401 with no call. Apollo's 401 and 403 are returned as
    Apollo sent them. A profile that is not a session is 500.
    """
    token = _bearer(authorization)
    if token is None:
        return failure(401, "session_invalid", "This session is not valid.")
    try:
        found = apollo.resolve(token)
    except ApolloError as exc:
        if exc.status in (401, 403):
            return exc.status, exc.body()
        return failure(500, "internal_error", "The request could not be completed.")
    if not isinstance(found, dict):
        return failure(500, "internal_error", "The request could not be completed.")
    user_id = found.get("user_id")
    permissions = found.get("permissions")
    if not isinstance(user_id, str) or _UUID.fullmatch(user_id.lower()) is None:
        return failure(500, "internal_error", "The request could not be completed.")
    if not isinstance(permissions, list) or not all(isinstance(code, str) for code in permissions):
        return failure(500, "internal_error", "The request could not be completed.")
    return {
        "user_id": user_id.lower(),
        "permissions": permissions,
        "practice_name": found.get("practice_name"),
        "timezone": found.get("timezone"),
        "patient_ids": found.get("patient_ids"),
    }


def _office(caller: dict[str, Any]) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    """The practice, timezone, and patient list a filing officer must have.

    Called only after ``submit_request`` is granted. Patient ids are compared
    in lowercase. Each missing field names itself.
    """
    practice_name = caller["practice_name"]
    timezone_name = caller["timezone"]
    patient_ids = caller["patient_ids"]
    if not isinstance(practice_name, str) or practice_name.strip() == "":
        return failure(500, "internal_error", "This account has no practice name.")
    if not isinstance(timezone_name, str) or timezone_name.strip() == "":
        return failure(500, "internal_error", "This account has no timezone.")
    if not isinstance(patient_ids, list):
        return failure(500, "internal_error", "This account has no patient list.")
    if not all(isinstance(patient_id, str) for patient_id in patient_ids):
        return failure(500, "internal_error", "A patient id on this account is not valid.")
    return {**caller, "patient_ids": {patient_id.lower() for patient_id in patient_ids}}


def _submission(body: object) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    """The body as a submission, or 400 when it is not one.

    A missing diagnosis or procedure list is kept as empty so the filing rules
    can report it. A patient id that is not a uuid, or a date that is not a
    calendar day, stops here.
    """
    if not isinstance(body, dict):
        return failure(400, "invalid_submission", "The request body must be an object.")
    unexpected = set(body) - _FIELDS
    if unexpected:
        return failure(400, "invalid_submission", f"unexpected field {sorted(unexpected)[0]}")
    patient_id = body.get("patient_id")
    if not isinstance(patient_id, str) or _UUID.fullmatch(patient_id.strip().lower()) is None:
        return failure(400, "invalid_submission", "Enter a patient.")
    service_date = _calendar_date(body.get("date_of_service"))
    if service_date is None:
        return failure(400, "invalid_submission", "Enter a date of service.")
    diagnosis = body.get("diagnosis")
    if "diagnosis" not in body or diagnosis is None:
        diagnosis = ""
    elif not isinstance(diagnosis, str):
        return failure(400, "invalid_submission", "Enter a diagnosis.")
    procedures = body.get("procedures")
    if "procedures" not in body or procedures is None:
        procedures = []
    elif not isinstance(procedures, list):
        return failure(400, "invalid_submission", "Enter the procedures.")
    lines: list[dict[str, Any]] = []
    for item in procedures:
        if not isinstance(item, dict):
            return failure(400, "invalid_submission", "Enter each procedure as an object.")
        extra = set(item) - _PROCEDURE_FIELDS
        if extra:
            return failure(400, "invalid_submission", f"unexpected field {sorted(extra)[0]}")
        lines.append(item)
    if "requester_notes" not in body or body.get("requester_notes") is None:
        notes = None
    elif not isinstance(body.get("requester_notes"), str):
        return failure(400, "invalid_submission", "Enter the note as text.")
    else:
        notes = body["requester_notes"]
        if notes.strip() == "":
            notes = None
    return {
        "patient_id": patient_id.strip().lower(),
        "diagnosis": diagnosis,
        "date_of_service": service_date,
        "requester_notes": notes,
        "procedures": lines,
    }


def _issues(
    gaia: GaiaClient,
    caller: dict[str, Any],
    parsed: dict[str, Any],
    now: datetime,
) -> list[dict[str, str]] | tuple[int, dict[str, Any]]:
    """Every filing problem for this submission. An empty list may be written.

    A valid diagnosis and a valid procedure list are written back onto
    ``parsed`` in the form Gaia stores. The member's plans are kept on
    ``parsed["_plans"]`` for the response.
    """
    issues: list[dict[str, str]] = []
    patient_id = parsed["patient_id"]
    if patient_id not in caller["patient_ids"]:
        issues.append(_issue("patient_id", "patient_not_linked", "This patient is not on your list."))
    service_date = parsed["date_of_service"]
    covered = _plans(gaia, patient_id)
    if isinstance(covered, tuple):
        return covered
    parsed["_plans"] = covered
    today = _local_today(caller["timezone"], now)
    if isinstance(today, tuple):
        return today
    if service_date < today:
        issues.append(
            _issue("date_of_service", "date_of_service_in_the_past", "The date of service is before today. Enter today or a later date.")
        )
    if service_date > today + _WINDOW:
        issues.append(
            _issue(
                "date_of_service",
                "date_of_service_too_far",
                "The date of service is more than a year out. Enter a date within 365 days.",
            )
        )
    diagnosis = parsed["diagnosis"].strip().upper()
    if _DIAGNOSIS.fullmatch(diagnosis) is None:
        issues.append(_issue("diagnosis", "diagnosis_invalid", "Enter an ICD-10 code, such as M54.5."))
    else:
        parsed["diagnosis"] = diagnosis
    procedures = parsed["procedures"]
    if not procedures:
        issues.append(_issue("procedures", "procedures_required", "Enter at least one procedure."))
    if len(procedures) > 20:
        issues.append(_issue("procedures", "too_many_procedures", "Enter 20 procedures or fewer."))
    stored: list[dict[str, Any]] = []
    for index, item in enumerate(procedures):
        code, system = _procedure_code(item, index, issues)
        units = _units(item, index, code, issues)
        if code is None or system is None or units is None:
            continue
        stored.append(
            {
                "line_number": index + 1,
                "code": code,
                "code_system": system,
                "units": units,
                "decision": "pending",
                "denial_reason": None,
            }
        )
    if len(stored) == len(procedures) and procedures:
        parsed["procedures"] = stored
    notes = parsed["requester_notes"]
    if isinstance(notes, str) and len(notes) > 10000:
        issues.append(_issue("requester_notes", "requester_notes_too_long", "Enter a note of 10,000 characters or fewer."))
    return issues


def _procedure_code(
    item: dict[str, Any],
    index: int,
    issues: list[dict[str, str]],
) -> tuple[str | None, str | None]:
    """The stored code and code system, or an issue and ``None`` for each that fails.

    Codes are uppercased. CPT is five digits. HCPCS is one letter A–V and four
    digits. An unknown code system does not also produce a code-shape issue.
    """
    raw_system = item.get("code_system")
    system = raw_system.strip().lower() if isinstance(raw_system, str) else ""
    if system not in ("cpt", "hcpcs"):
        issues.append(_issue(f"procedures[{index}].code_system", "procedure_code_system_invalid", "Choose cpt or hcpcs."))
        system = None
    raw_code = item.get("code")
    code = raw_code.strip().upper() if isinstance(raw_code, str) else ""
    if system == "cpt" and _CPT.fullmatch(code) is None:
        issues.append(
            _issue(
                f"procedures[{index}].code",
                "procedure_code_invalid",
                "Enter a CPT code of five digits.",
            )
        )
        code = None
    elif system == "hcpcs" and _HCPCS.fullmatch(code) is None:
        issues.append(
            _issue(
                f"procedures[{index}].code",
                "procedure_code_invalid",
                "Enter an HCPCS code of one letter A–V and four digits.",
            )
        )
        code = None
    elif system is None:
        code = None
    return code, system


def _units(item: dict[str, Any], index: int, code: str | None, issues: list[dict[str, str]]) -> int | None:
    """A whole number of units from 1 through 30.

    ``True`` and ``False`` are refused because they are not whole numbers.
    More than 30 is ``units_too_high`` and names the procedure code.
    """
    units = item.get("units")
    field = f"procedures[{index}].units"
    if type(units) is not int or units < 1:
        issues.append(_issue(field, "units_invalid", "Enter a whole number of units from 1 through 30."))
        return None
    if units > 30:
        shown = code if code is not None else "This procedure"
        if code is not None:
            message = (
                f"Procedure {shown} lists {units} units. Enter 30 or fewer. "
                "More than 30 is treated as a typo and is not accepted."
            )
        else:
            message = (
                f"{shown} lists {units} units. Enter 30 or fewer. "
                "More than 30 is treated as a typo and is not accepted."
            )
        issues.append(_issue(field, "units_too_high", message))
        return None
    return units


def _create(
    gaia: GaiaClient,
    caller: dict[str, Any],
    parsed: dict[str, Any],
    key: str | None,
    now: datetime,
    plans: list[dict[str, Any]],
) -> tuple[int, dict[str, Any]]:
    """Insert the pending request and its submitted step in one transaction.

    The chosen ``coverage_id`` and ``coverage_note`` are stored on the request.
    ``created_at`` and the step time are the same stamp. A duplicate
    idempotency key means another replica won the insert: that row is read
    and replayed.
    """
    request_id = str(uuid.uuid4())
    stamp = _stamp(now)
    coverage_id, coverage_note = _chosen_plan(plans, parsed["date_of_service"])
    row: dict[str, Any] = {
        "id": request_id,
        "patient_id": parsed["patient_id"],
        "requester_id": caller["user_id"],
        "procedures": parsed["procedures"],
        "diagnosis": parsed["diagnosis"],
        "date_of_service": parsed["date_of_service"].isoformat(),
        "coverage_id": coverage_id,
        "coverage_note": coverage_note,
        "requester_notes": parsed["requester_notes"],
        "approval_status": "pending",
        "idempotency_key": key,
        "created_at": stamp,
        "updated_at": stamp,
    }
    workflow = {
        "request_id": request_id,
        "steps": [
            {
                "action": "submitted",
                "actor_kind": "user",
                "actor_user_id": caller["user_id"],
                "at": stamp,
                "assigned_to": None,
                "outcome": None,
            }
        ],
    }
    try:
        written = gaia.transaction(
            [
                {"op": "insert", "table": "requests", "rows": [row]},
                {"op": "insert", "table": "request_workflows", "rows": [workflow]},
            ]
        )
    except GaiaError as exc:
        if exc.status == 409 and exc.constraint == "requests_idempotency_key_unique" and key is not None:
            existing = _existing_request(gaia, caller["user_id"], key)
            if isinstance(existing, tuple):
                return existing
            if existing is not None:
                return _replay(gaia, caller, existing, parsed)
        return failure(500, "internal_error", "The request could not be completed.")
    stored = _inserted_request(written)
    if stored is None:
        return failure(500, "internal_error", "The request could not be completed.")
    return _project(gaia, caller, stored)


def _replay(
    gaia: GaiaClient,
    caller: dict[str, Any],
    existing: dict[str, Any],
    parsed: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Return the stored request when this key was already used for the same body.

    The filing rules are not run again. A different body is 409. Comparison
    uses the normalized diagnosis, notes, and procedure lines.
    """
    submitted = _canonical(parsed)
    if submitted is None or submitted != _stored_canonical(existing):
        return failure(409, "idempotency_conflict", "This idempotency key was already used for a different submission.")
    return _project(gaia, caller, existing)


def _project(
    gaia: GaiaClient,
    caller: dict[str, Any],
    stored: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """The officer projection of a stored request.

    ``health_plan_id`` is read from the coverage row stored on the request.
    ``coverage_note`` is the note stored with that choice. ``patient_name`` is
    read from the member account. Procedure lines omit ``denial_reason``.
    """
    patient_id = stored.get("patient_id")
    service_date = _calendar_date(stored.get("date_of_service"))
    created_at = stored.get("created_at")
    procedures = stored.get("procedures")
    approval_status = stored.get("approval_status", "pending")
    if not isinstance(patient_id, str) or service_date is None or not isinstance(created_at, str):
        return failure(500, "internal_error", "The request could not be completed.")
    if not isinstance(approval_status, str):
        return failure(500, "internal_error", "The request could not be completed.")
    if not isinstance(procedures, list):
        return failure(500, "internal_error", "The request could not be completed.")
    name = _patient_name(gaia, patient_id)
    if isinstance(name, tuple):
        return name
    coverage_id = stored.get("coverage_id")
    if coverage_id is not None and not isinstance(coverage_id, str):
        return failure(500, "internal_error", "The request could not be completed.")
    plan_id = _stored_plan_id(gaia, coverage_id)
    if isinstance(plan_id, tuple):
        return plan_id
    coverage_note = stored.get("coverage_note")
    if coverage_note is not None and not isinstance(coverage_note, str):
        return failure(500, "internal_error", "The request could not be completed.")
    shown: list[dict[str, Any]] = []
    for line in procedures:
        if not isinstance(line, dict):
            return failure(500, "internal_error", "The request could not be completed.")
        shown.append(
            {
                "line_number": line.get("line_number"),
                "code": line.get("code"),
                "code_system": line.get("code_system"),
                "units": line.get("units"),
                "decision": line.get("decision"),
            }
        )
    return 201, {
        "id": stored.get("id"),
        "date_of_service": service_date.isoformat(),
        "diagnosis": stored.get("diagnosis"),
        "approval_status": approval_status,
        "procedures": shown,
        "patient_id": patient_id,
        "health_plan_id": plan_id,
        "coverage_note": coverage_note,
        "patient_name": name,
        "practice_name": caller["practice_name"],
        "requester_notes": stored.get("requester_notes"),
        "created_at": created_at,
    }


def _existing_request(
    gaia: GaiaClient,
    requester_id: str,
    key: str,
) -> dict[str, Any] | None | tuple[int, dict[str, Any]]:
    """The request this officer already stored under this idempotency key.

    The key is scoped to ``requester_id``. No row means the key was never
    stored, including after a refused call.
    """
    try:
        found = gaia.select(
            {
                "table": "requests",
                "columns": [
                    "id",
                    "patient_id",
                    "diagnosis",
                    "date_of_service",
                    "coverage_id",
                    "coverage_note",
                    "requester_notes",
                    "procedures",
                    "approval_status",
                    "created_at",
                ],
                "filters": [
                    {"column": "requester_id", "op": "eq", "value": requester_id},
                    {"column": "idempotency_key", "op": "eq", "value": key},
                ],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return None
    return rows[0]


def _plans(gaia: GaiaClient, patient_id: str) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Every coverage plan for this member.

    A plan covers a date when the date falls on ``coverage_start``, on
    ``coverage_end``, or between them. The primary flag chooses which id the
    response reports.
    """
    try:
        found = gaia.select(
            {
                "table": "patient_health_coverage",
                "columns": ["coverage_id", "health_plan_id", "coverage_start", "coverage_end", "is_primary"],
                "filters": [{"column": "patient_id", "op": "eq", "value": patient_id}],
                "limit": 50,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None:
        return failure(500, "internal_error", "The request could not be completed.")
    plans: list[dict[str, Any]] = []
    for row in rows:
        start = _calendar_date(row.get("coverage_start"))
        end = _calendar_date(row.get("coverage_end"))
        coverage_id = row.get("coverage_id")
        plan_id = row.get("health_plan_id")
        if start is None or end is None or not isinstance(plan_id, str) or not isinstance(coverage_id, str):
            return failure(500, "internal_error", "The request could not be completed.")
        plans.append(
            {
                "coverage_id": coverage_id,
                "id": plan_id,
                "start": start,
                "end": end,
                "primary": row.get("is_primary") is True,
            }
        )
    return plans


def _patient_name(gaia: GaiaClient, patient_id: str) -> str | tuple[int, dict[str, Any]]:
    """The member's account name. It is read for the response and is not stored on the request."""
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["name"],
                "filters": [{"column": "id", "op": "eq", "value": patient_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None or len(rows) != 1 or not isinstance(rows[0].get("name"), str):
        return failure(500, "internal_error", "The request could not be completed.")
    return rows[0]["name"]


def _chosen_plan(plans: list[dict[str, Any]], service_date: date) -> tuple[str | None, str | None]:
    """The coverage row to store, and a note when the office should see one.

    The primary plan is stored when it contains the date. Otherwise the single
    non-primary plan that contains the date is stored, and the note names it.
    Several non-primary plans store no row and ask the office to choose. No
    covering plan stores neither. The request is still created.
    """
    covering = [plan for plan in plans if plan["start"] <= service_date <= plan["end"]]
    primary = next((plan for plan in covering if plan["primary"]), None)
    if primary is not None:
        return primary["coverage_id"], None
    others = [plan for plan in covering if not plan["primary"]]
    if len(others) == 1:
        return others[0]["coverage_id"], f"A non-primary plan, {others[0]['id']}, was used for this request."
    if len(others) > 1:
        return None, "More than one plan covers the date of service. Choose a plan."
    return None, None


def _stored_plan_id(gaia: GaiaClient, coverage_id: str | None) -> str | None | tuple[int, dict[str, Any]]:
    """The plan id of the coverage row stored on the request.

    A missing row, including one removed after filing, leaves the id null.
    """
    if coverage_id is None:
        return None
    try:
        found = gaia.select(
            {
                "table": "patient_health_coverage",
                "columns": ["health_plan_id"],
                "filters": [{"column": "coverage_id", "op": "eq", "value": coverage_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return None
    plan_id = rows[0].get("health_plan_id")
    if not isinstance(plan_id, str):
        return failure(500, "internal_error", "The request could not be completed.")
    return plan_id


def _canonical(parsed: dict[str, Any]) -> dict[str, Any] | None:
    """The submission in the form used to compare idempotency keys.

    Diagnosis and procedure codes are normalized. ``None`` means this body
    cannot be compared with a stored request.
    """
    diagnosis = parsed["diagnosis"]
    if not isinstance(diagnosis, str):
        return None
    lines: list[dict[str, Any]] = []
    for item in parsed["procedures"]:
        if not isinstance(item, dict):
            return None
        system = item.get("code_system")
        code = item.get("code")
        units = item.get("units")
        if not isinstance(system, str) or not isinstance(code, str) or type(units) is not int:
            return None
        lines.append({"code": code.strip().upper(), "code_system": system.strip().lower(), "units": units})
    return {
        "patient_id": parsed["patient_id"],
        "diagnosis": diagnosis.strip().upper(),
        "date_of_service": parsed["date_of_service"].isoformat(),
        "requester_notes": parsed["requester_notes"],
        "procedures": lines,
    }


def _stored_canonical(stored: dict[str, Any]) -> dict[str, Any]:
    """The same comparison form read back from a stored request.

    Line numbers, decisions, and denial reasons are left out, because the
    client does not send them.
    """
    procedures = stored.get("procedures")
    lines = procedures if isinstance(procedures, list) else []
    return {
        "patient_id": stored.get("patient_id"),
        "diagnosis": stored.get("diagnosis"),
        "date_of_service": stored.get("date_of_service"),
        "requester_notes": stored.get("requester_notes"),
        "procedures": [
            {"code": line.get("code"), "code_system": line.get("code_system"), "units": line.get("units")}
            for line in lines
            if isinstance(line, dict)
        ],
    }


def _inserted_request(written: object) -> dict[str, Any] | None:
    """The request row from the first result of the filing transaction."""
    if not isinstance(written, dict):
        return None
    results = written.get("results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return None
    rows = results[0].get("rows")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    return rows[0]


def _rows(selected: object) -> list[dict[str, Any]] | None:
    """The rows of a Gaia select, or ``None`` when the result is not that shape."""
    if not isinstance(selected, dict):
        return None
    rows = selected.get("rows")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows


def _local_today(timezone_name: str, now: datetime) -> date | tuple[int, dict[str, Any]]:
    """Today's calendar date in the officer's timezone.

    Maine and Hawaii can disagree on the date near midnight. An unknown
    timezone name is 500.
    """
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        return failure(500, "internal_error", "The request could not be completed.")
    return now.astimezone(zone).date()


def _calendar_date(value: object) -> date | None:
    """A ``YYYY-MM-DD`` date. ``2026-02-31`` and any other form return ``None``."""
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    if parsed.isoformat() != value:
        return None
    return parsed


def _idempotency_key(value: str | None) -> str | None:
    """The idempotency key, or ``None`` when the header is missing or blank.

    A blank header is treated as no key, so it is not stored.
    """
    if value is None:
        return None
    key = value.strip()
    if key == "":
        return None
    return key


def _bearer(authorization: str | None) -> str | None:
    """The token from an ``Authorization: Bearer`` header, or ``None``."""
    if authorization is None:
        return None
    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or token == "" or " " in token:
        return None
    return token


def _stamp(now: datetime) -> str:
    """``now`` as a UTC timestamp with a ``Z``. The request and its first step share it."""
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _issue(field: str, code: str, message: str) -> dict[str, str]:
    """One entry of ``error.issues``: the field, the issue code, and the message."""
    return {"field": field, "code": code, "message": message}


def _rejected(issues: list[dict[str, str]]) -> tuple[int, dict[str, Any]]:
    """422 ``submission_invalid`` with every filing issue. Nothing was written."""
    return 422, {"error": {"code": "submission_invalid", "message": _MESSAGE, "issues": issues}}
