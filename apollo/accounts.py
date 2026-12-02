"""Create, delete, disable, and enable an account.

Create is unauthenticated. The stored user has no type and no links: name,
user type, practice, and timezone are null. The session columns are left
unset. Email is trimmed and lowercased before the insert. The database only
requires that stored text to be non-empty, so an address with no ``@`` or no
dotted domain is refused here.

Delete, disable, and enable require an admin session. Delete removes an empty
patient list in the same transaction as the account. A non-empty list, an
account named by a request or a workflow row, or a member who still has a
coverage row, stays. Disable sets
``disabled_at`` and revokes the current session. The row stays. Enable clears
``disabled_at`` and leaves that revoked session in place.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from gaia.client import GaiaClient, GaiaError

_EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_EMAIL_UNIQUE = "users_email_unique"
_IN_USE = (
    "This account is named by a request or a workflow row, its patient list is not empty, "
    "or the member still has a coverage row."
)
_IN_USE_CONSTRAINTS = frozenset(
    {
        "patients_doctor_id_fkey",
        "patient_health_coverage_patient_id_fkey",
        "requests_requester_id_fkey",
        "requests_last_reviewed_by_fkey",
        "request_workflows_assigned_to_fkey",
    }
)


def create_account(gaia: GaiaClient, body: object) -> tuple[int, dict[str, Any]]:
    """Insert one account. ``201`` returns ``user_id`` and the stored email."""
    email = submitted_email(body)
    if isinstance(email, tuple):
        return email
    try:
        inserted = gaia.insert(
            {
                "table": "users",
                "rows": [
                    {
                        "email": email,
                        "name": None,
                        "user_type": None,
                        "practice_name": None,
                        "timezone": None,
                    }
                ],
            }
        )
    except GaiaError as exc:
        if exc.status == 409 and exc.code == "constraint_violation" and exc.constraint == _EMAIL_UNIQUE:
            return failure(409, "email_already_registered", "This email is already registered.")
        return failure(500, "internal_error", "The request could not be completed.")
    row = _inserted_row(inserted)
    if row is None:
        return failure(500, "internal_error", "The request could not be completed.")
    return 201, {"user_id": row["id"], "email": row["email"]}


def delete_account(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any] | None]:
    """Delete an account. A non-empty patient list or an audit reference deletes nothing."""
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
    operations: list[dict[str, Any]] = []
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
    raw = body.get("email")
    if not isinstance(raw, str):
        return failure(400, "invalid_email", "Enter an email address.")
    email = raw.strip().lower()
    if _EMAIL.fullmatch(email) is None:
        return failure(400, "invalid_email", "Enter an email address.")
    return email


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
    return row
