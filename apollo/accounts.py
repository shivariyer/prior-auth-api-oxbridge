"""Create, update, delete, disable, and enable an account, and record coverage.

Create with no session registers the caller as a member. An admin session
creates the account in the body and leaves that session as it is. The admin
may choose the user type; omitted means member. An officer also stores a
practice name and a timezone. The name is trimmed and cannot be blank. The
email is trimmed and lowercased. No coverage row is written. The database
only requires the stored email to be non-empty, so an address with no ``@``
or no dotted domain is refused here.

The account, or an admin, can change the name and the email. A member, or an
admin, can record or remove that member's coverage. Removing coverage leaves
the account.

Delete, disable, and enable require an admin session. Delete removes the
coverage row and an empty patient list in the same transaction as the
account. The coverage delete is kept only when the account delete commits. A
non-empty list, an account named by a request or a workflow row, or an
account that is on an officer or reviewer list, stays. Disable sets
``disabled_at`` and revokes the current session. The row stays. Enable clears
``disabled_at`` and leaves that revoked session in place.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any

from gaia.client import GaiaClient, GaiaError

_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EMAIL_UNIQUE = "users_email_unique"
_PLAN_ID = "patient_health_coverage_plan_id_unique"
_COVERAGE_PK = "patient_health_coverage_pkey"
_COVERAGE_SHAPE = frozenset({"coverage_dates", "coverage_list_valid", "coverage_names_present"})
_SPAN_KEYS = frozenset({"health_plan_name", "health_plan_id", "coverage_start", "coverage_end"})
_IN_USE = (
    "This account is named by a request or a workflow row, its patient list is not empty, "
    "or its id is on an officer or reviewer list."
)
_IN_USE_CONSTRAINTS = frozenset(
    {
        "patients_doctor_id_fkey",
        "patient_health_coverage_patient_id_fkey",
        "requests_patient_id_fkey",
        "requests_requester_id_fkey",
        "requests_last_reviewed_by_fkey",
        "request_workflows_assigned_to_fkey",
        "users_on_patient_list",
    }
)
_COVERAGE_DENIED = "Only a member may record their own coverage, and an admin may record it for a member."
_COVERAGE_REMOVE_DENIED = "Only a member may remove their own coverage, and an admin may remove it for a member."


def create_account(
    gaia: GaiaClient,
    body: object,
    authorization: str | None,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any]]:
    """Insert one account. ``201`` returns the id, name, email, and user type."""
    if authorization is not None:
        caller = _admin(gaia, authorization, now, "create")
        if isinstance(caller, tuple):
            return caller
    fields = _create_fields(body, admin=authorization is not None)
    if _is_error(fields):
        return fields
    name, email, user_type, practice_name, timezone_name = fields
    try:
        inserted = gaia.insert(
            {
                "table": "users",
                "rows": [
                    {
                        "email": email,
                        "name": name,
                        "user_type": user_type,
                        "practice_name": practice_name,
                        "timezone": timezone_name,
                    }
                ],
            }
        )
    except GaiaError as exc:
        mapped = _create_error(exc)
        if mapped is not None:
            return mapped
        return failure(500, "internal_error", "The request could not be completed.")
    row = _inserted_row(inserted)
    if row is None:
        return failure(500, "internal_error", "The request could not be completed.")
    return 201, {
        "user_id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "user_type": row["user_type"],
    }


def delete_account(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any] | None]:
    """Delete an account. A list or an audit reference deletes nothing, including coverage."""
    caller = _admin(gaia, authorization, now, "delete")
    if isinstance(caller, tuple):
        return caller
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id"],
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _selected_rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return failure(404, "unknown_user", "This account does not exist.")
    patients = _patient_list(gaia, user_id)
    if isinstance(patients, tuple):
        # This is a failure tuple.
        return patients
    operations: list[dict[str, Any]] = [
        {
            "op": "delete",
            "table": "patient_health_coverage",
            "filters": [{"column": "patient_id", "op": "eq", "value": user_id}],
        }
    ]
    if patients is not None:
        # If not None, then `patients` is an empty list.
        operations.append(
            {
                "op": "delete",
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": user_id}],
                "require_count": 1,
            }
        )
    operations.append(
        {
            "op": "delete",
            "table": "users",
            "filters": [{"column": "id", "op": "eq", "value": user_id}],
            "require_count": 1,
        }
    )
    try:
        gaia.transaction(operations)
    except GaiaError as exc:
        if exc.status == 409 and exc.code == "constraint_violation" and exc.constraint in _IN_USE_CONSTRAINTS:
            # This would happen if the account is named by a request or a workflow row.
            return failure(409, "account_in_use", _IN_USE)
        return failure(500, "internal_error", "The request could not be completed.")
    return 204, None


def disable_account(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any] | None]:
    """Disable an account. An account that is already disabled is left as it is."""
    return _set_disabled(gaia, authorization, user_id, now=now, disabling=True)


def enable_account(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any] | None]:
    """Enable an account. An account that is already enabled is left as it is."""
    return _set_disabled(gaia, authorization, user_id, now=now, disabling=False)


def update_account(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    body: object,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any]]:
    """Change the name, the email, or both. The session stays."""
    from apollo.sessions import _session_user

    caller = _session_user(gaia, authorization, now)
    if isinstance(caller, tuple):
        return caller
    if caller["user_id"].lower() != user_id and caller["user_type"] != "admin":
        return failure(403, "permission_denied", "Only this account or an admin may update an account.")
    fields = _update_fields(body)
    if _is_error(fields):
        return fields
    name, email = fields
    if caller["user_id"].lower() == user_id:
        current = caller
    else:
        loaded = _account_name(gaia, user_id)
        if isinstance(loaded, tuple):
            return loaded
        current = loaded
    changes: dict[str, Any] = {}
    stored_name = current["name"]
    stored_email = current["email"]
    if name is not None:
        changes["name"] = name
        stored_name = name
    if email is not None and email != current["email"]:
        changes["email"] = email
        stored_email = email
    if changes:
        try:
            gaia.update(
                {
                    "table": "users",
                    "filters": [{"column": "id", "op": "eq", "value": user_id}],
                    "set": changes,
                    "require_count": 1,
                }
            )
        except GaiaError as exc:
            if exc.status == 409 and exc.code == "constraint_violation" and exc.constraint == _EMAIL_UNIQUE:
                return failure(409, "email_already_registered", "This email is already registered.")
            return failure(500, "internal_error", "The request could not be completed.")
    return 200, {"user_id": user_id, "name": stored_name, "email": stored_email}


def set_coverage(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    body: object,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any]]:
    """Insert or replace the member's coverage row. The account stays."""
    allowed = _coverage_caller(gaia, authorization, user_id, now, writing=True)
    if _is_error(allowed):
        return allowed
    _caller, account_type = allowed
    if account_type != "member":
        return failure(409, "coverage_member", "Coverage belongs to a member account.")
    fields = _coverage_fields(body)
    if isinstance(fields, tuple):
        return fields
    existing = _coverage_row(gaia, user_id)
    if isinstance(existing, tuple):
        return existing
    stored = {"patient_id": user_id, **fields}
    if existing is None:
        try:
            gaia.insert({"table": "patient_health_coverage", "rows": [stored]})
        except GaiaError as exc:
            if exc.constraint == _COVERAGE_PK:
                replaced = _write_coverage(gaia, user_id, fields)
                if isinstance(replaced, tuple):
                    return replaced
                return 200, stored
            return _coverage_error(exc)
        return 201, stored
    replaced = _write_coverage(gaia, user_id, fields)
    if isinstance(replaced, tuple):
        return replaced
    return 200, stored


def delete_coverage(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any] | None]:
    """Remove the coverage row. The account, requests, and patient lists stay."""
    allowed = _coverage_caller(gaia, authorization, user_id, now, writing=False)
    if _is_error(allowed):
        return allowed
    existing = _coverage_row(gaia, user_id)
    if isinstance(existing, tuple):
        return existing
    if existing is None:
        return failure(404, "coverage_not_found", "This member has no coverage row.")
    try:
        gaia.delete(
            {
                "table": "patient_health_coverage",
                "filters": [{"column": "patient_id", "op": "eq", "value": user_id}],
                "require_count": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    return 204, None


def _is_error(result: object) -> bool:
    return isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], int)


def failure(status: int, code: str, message: str) -> tuple[int, dict[str, Any]]:
    """The shared error body. ``issues`` is empty until a call reports several."""
    return status, {"error": {"code": code, "message": message, "issues": []}}


def submitted_email(body: object) -> str | tuple[int, dict[str, Any]]:
    """The trimmed, lowercased address, or a 400 ``invalid_email`` response."""
    if not isinstance(body, dict):
        return failure(400, "invalid_email", "The request body must be an object.")
    unexpected = set(body) - {"email"}
    if unexpected:
        return failure(400, "invalid_email", f"unexpected field {sorted(unexpected)[0]}")
    return _email_text(body.get("email"))


def _set_disabled(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    *,
    now: datetime,
    disabling: bool,
) -> tuple[int, dict[str, Any] | None]:
    caller = _admin(gaia, authorization, now, "disable" if disabling else "enable")
    if isinstance(caller, tuple):
        return caller
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id", "disabled_at"],
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _selected_rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return failure(404, "unknown_user", "This account does not exist.")
    disabled_at = rows[0].get("disabled_at")
    if (disabled_at is not None) == disabling:
        return 204, None
    if disabled_at is not None and not isinstance(disabled_at, str):
        return failure(500, "internal_error", "The request could not be completed.")
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    changes: dict[str, Any] = {"disabled_at": stamp, "session_revoked_at": stamp} if disabling else {"disabled_at": None}
    try:
        gaia.update(
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "set": changes,
                "require_count": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    return 204, None


def _admin(
    gaia: GaiaClient,
    authorization: str | None,
    now: datetime,
    action: str,
) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    from apollo.sessions import _session_user

    caller = _session_user(gaia, authorization, now)
    if isinstance(caller, tuple):
        return caller
    if caller["user_type"] != "admin":
        return failure(403, "permission_denied", f"Only an admin may {action} an account.")
    return caller


def _patient_list(gaia: GaiaClient, user_id: str) -> list[str] | None | tuple[int, dict[str, Any]]:
    """The account's patient list, ``None`` when it has no ``patients`` row, or an error."""
    try:
        found = gaia.select(
            {
                "table": "patients",
                "columns": ["patient_ids"],
                "filters": [{"column": "doctor_id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _selected_rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return None
    patient_ids = rows[0].get("patient_ids")
    if not isinstance(patient_ids, list) or not all(isinstance(patient_id, str) for patient_id in patient_ids):
        return failure(500, "internal_error", "The request could not be completed.")
    if patient_ids:
        return failure(409, "account_in_use", _IN_USE)
    return patient_ids


def _selected_rows(selected: object) -> list[dict[str, Any]] | None:
    if not isinstance(selected, dict):
        return None
    rows = selected.get("rows")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows


def _inserted_row(inserted: object) -> dict[str, Any] | None:
    if not isinstance(inserted, dict):
        return None
    rows = inserted.get("rows")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    row = rows[0]
    if not isinstance(row.get("id"), str) or not isinstance(row.get("email"), str):
        return None
    if not isinstance(row.get("name"), str) or not isinstance(row.get("user_type"), str) or row["user_type"].strip() == "":
        return None
    return row


def _email_text(raw: object) -> str | tuple[int, dict[str, Any]]:
    if not isinstance(raw, str):
        return failure(400, "invalid_email", "Enter an email address.")
    email = raw.strip().lower()
    if _EMAIL.fullmatch(email) is None:
        return failure(400, "invalid_email", "Enter an email address.")
    return email


def _name(raw: object) -> str | tuple[int, dict[str, Any]]:
    if not isinstance(raw, str):
        return failure(400, "invalid_name", "Enter a name.")
    name = raw.strip()
    if name == "":
        return failure(400, "invalid_name", "Enter a name.")
    return name


def _create_fields(
    body: object,
    *,
    admin: bool,
) -> tuple[str, str, str, str | None, str | None] | tuple[int, dict[str, Any]]:
    if not isinstance(body, dict):
        return failure(400, "invalid_account", "The request body must be an object.")
    allowed = {"name", "email", "user_type", "practice_name", "timezone"} if admin else {"name", "email"}
    unexpected = set(body) - allowed
    if unexpected:
        return failure(400, "invalid_account", f"unexpected field {sorted(unexpected)[0]}")
    name = _name(body.get("name"))
    if isinstance(name, tuple):
        return name
    email = _email_text(body.get("email"))
    if isinstance(email, tuple):
        return email
    if "user_type" in body:
        user_type = _user_type_text(body.get("user_type"))
        if isinstance(user_type, tuple):
            return user_type
    else:
        user_type = "member"
    if user_type == "officer":
        practice_name = _trimmed_text(body.get("practice_name"))
        if practice_name is None:
            return failure(400, "invalid_practice", "Enter a practice name.")
        timezone_name = _trimmed_text(body.get("timezone"))
        if timezone_name is None:
            return failure(400, "invalid_timezone", "Enter an IANA timezone.")
        return name, email, user_type, practice_name, timezone_name
    if "practice_name" in body or "timezone" in body:
        return failure(400, "invalid_account", "Only an officer has a practice name and a timezone.")
    return name, email, user_type, None, None


def _user_type_text(raw: object) -> str | tuple[int, dict[str, Any]]:
    if not isinstance(raw, str) or raw.strip() == "":
        return failure(400, "invalid_user_type", "Choose a user type.")
    return raw.strip()


def _trimmed_text(raw: object) -> str | None:
    if not isinstance(raw, str) or raw.strip() == "":
        return None
    return raw.strip()


def _create_error(exc: GaiaError) -> tuple[int, dict[str, Any]] | None:
    if exc.status != 409 or exc.code != "constraint_violation":
        return None
    if exc.constraint == _EMAIL_UNIQUE:
        return failure(409, "email_already_registered", "This email is already registered.")
    if exc.constraint == "users_timezone_iana":
        return failure(400, "invalid_timezone", "Enter an IANA timezone.")
    if exc.constraint == "users_name_present":
        return failure(400, "invalid_name", "Enter a name.")
    if exc.constraint == "users_type_fields":
        return failure(400, "invalid_account", "An officer account has a practice name and a timezone.")
    if exc.constraint in {"users_user_type_fkey", "users_user_type_present"}:
        return failure(400, "invalid_user_type", "Choose a user type.")
    return None


def _update_fields(body: object) -> tuple[str | None, str | None] | tuple[int, dict[str, Any]]:
    if not isinstance(body, dict):
        return failure(400, "invalid_account", "The request body must be an object.")
    unexpected = set(body) - {"name", "email"}
    if unexpected:
        return failure(400, "invalid_account", f"unexpected field {sorted(unexpected)[0]}")
    name: str | None = None
    email: str | None = None
    if "name" in body:
        parsed_name = _name(body.get("name"))
        if isinstance(parsed_name, tuple):
            return parsed_name
        name = parsed_name
    if "email" in body:
        parsed_email = _email_text(body.get("email"))
        if isinstance(parsed_email, tuple):
            return parsed_email
        email = parsed_email
    return name, email


def _account_name(gaia: GaiaClient, user_id: str) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id", "name", "email"],
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _selected_rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return failure(404, "unknown_user", "This account does not exist.")
    name = rows[0].get("name")
    email = rows[0].get("email")
    if not isinstance(email, str) or not (name is None or isinstance(name, str)):
        return failure(500, "internal_error", "The request could not be completed.")
    return {"name": name, "email": email}


def _coverage_caller(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    now: datetime,
    *,
    writing: bool,
) -> tuple[dict[str, Any], str | None] | tuple[int, dict[str, Any]]:
    from apollo.sessions import _session_user

    caller = _session_user(gaia, authorization, now)
    if isinstance(caller, tuple):
        return caller
    message = _COVERAGE_DENIED if writing else _COVERAGE_REMOVE_DENIED
    is_self = caller["user_id"].lower() == user_id
    is_admin = caller["user_type"] == "admin"
    if not is_self and not is_admin:
        return failure(403, "permission_denied", message)
    if is_self and caller["user_type"] != "member":
        return failure(403, "permission_denied", message)
    if is_admin and not is_self:
        account_type = _account_type(gaia, user_id)
        if isinstance(account_type, tuple):
            return account_type
        if writing and account_type != "member":
            return failure(409, "coverage_member", "Coverage belongs to a member account.")
        return caller, account_type
    return caller, caller["user_type"]


def _account_type(gaia: GaiaClient, user_id: str) -> str | None | tuple[int, dict[str, Any]]:
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id", "user_type"],
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _selected_rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return failure(404, "unknown_user", "This account does not exist.")
    account_type = rows[0].get("user_type")
    if account_type is not None and not isinstance(account_type, str):
        return failure(500, "internal_error", "The request could not be completed.")
    return account_type


def _coverage_row(gaia: GaiaClient, user_id: str) -> dict[str, Any] | None | tuple[int, dict[str, Any]]:
    try:
        found = gaia.select(
            {
                "table": "patient_health_coverage",
                "columns": [
                    "patient_id",
                    "health_plan_name",
                    "health_plan_id",
                    "coverage_start",
                    "coverage_end",
                    "coverage_list",
                ],
                "filters": [{"column": "patient_id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _selected_rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return None
    return rows[0]


def _write_coverage(gaia: GaiaClient, user_id: str, fields: dict[str, Any]) -> None | tuple[int, dict[str, Any]]:
    try:
        gaia.update(
            {
                "table": "patient_health_coverage",
                "filters": [{"column": "patient_id", "op": "eq", "value": user_id}],
                "set": fields,
                "require_count": 1,
            }
        )
    except GaiaError as exc:
        return _coverage_error(exc)
    return None


def _coverage_error(exc: GaiaError) -> tuple[int, dict[str, Any]]:
    if exc.status == 409 and exc.code == "constraint_violation":
        if exc.constraint == _PLAN_ID:
            return failure(409, "plan_id_already_registered", "This plan id is already registered.")
        if exc.constraint == "coverage_member":
            return failure(409, "coverage_member", "Coverage belongs to a member account.")
        if exc.constraint in _COVERAGE_SHAPE:
            return failure(
                400,
                "invalid_coverage",
                "Enter coverage that has a start and an end, with the end on or after the start.",
            )
    return failure(500, "internal_error", "The request could not be completed.")


def _coverage_fields(body: object) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    if not isinstance(body, dict):
        return failure(400, "invalid_coverage", "The request body must be an object.")
    unexpected = set(body) - {"health_plan_name", "health_plan_id", "coverage_start", "coverage_end", "coverage_list"}
    if unexpected:
        return failure(400, "invalid_coverage", f"unexpected field {sorted(unexpected)[0]}")
    if not {"health_plan_name", "health_plan_id", "coverage_start", "coverage_end"} <= set(body):
        return failure(400, "invalid_coverage", "Enter the plan, the plan id, and the coverage dates.")
    span = _span(body, listed=False)
    if isinstance(span, tuple):
        return span
    raw_list = body.get("coverage_list", [])
    if not isinstance(raw_list, list):
        return failure(
            400,
            "invalid_coverage",
            "Enter coverage that has a start and an end, with the end on or after the start.",
        )
    spans: list[dict[str, str]] = []
    for item in raw_list:
        parsed = _span(item, listed=True)
        if isinstance(parsed, tuple):
            return parsed
        spans.append(parsed)
    return {**span, "coverage_list": spans}


def _span(value: object, *, listed: bool) -> dict[str, str] | tuple[int, dict[str, Any]]:
    if not isinstance(value, dict) or (listed and set(value) != _SPAN_KEYS):
        return failure(
            400,
            "invalid_coverage",
            "Enter coverage that has a start and an end, with the end on or after the start.",
        )
    plan_name = _plan_text(value.get("health_plan_name"))
    plan_id = _plan_text(value.get("health_plan_id"))
    start = _calendar_date(value.get("coverage_start"))
    end = _calendar_date(value.get("coverage_end"))
    if plan_name is None or plan_id is None or start is None or end is None or end < start:
        return failure(
            400,
            "invalid_coverage",
            "Enter coverage that has a start and an end, with the end on or after the start.",
        )
    return {
        "health_plan_name": plan_name,
        "health_plan_id": plan_id,
        "coverage_start": start.isoformat(),
        "coverage_end": end.isoformat(),
    }


def _plan_text(raw: object) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text == "":
        return None
    return text


def _calendar_date(raw: object) -> date | None:
    if not isinstance(raw, str) or _DATE.fullmatch(raw) is None:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None
