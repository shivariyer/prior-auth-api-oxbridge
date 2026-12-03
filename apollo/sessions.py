"""Log in, resolve a session, and read or replace an account's permissions.

Login is unauthenticated. A known email, including an account with no user
type, replaces the previous session. The database stores the SHA-256 hash,
the expiry twelve hours out, and a cleared ``session_revoked_at``. The
plaintext token is returned once and is not logged.

Resolve hashes the bearer token and asks Gaia for that hash. A session is
usable when the hash matches, ``session_revoked_at`` is null, now is
before ``token_expires_at``, and ``disabled_at`` is null. Permissions and the
patient list are read on that call. Logout sets ``session_revoked_at`` and
leaves the hash in place until the next login. A missing, revoked, or expired
token is the same refusal. A disabled account is refused while the row stays.

GetPermissions returns that same account body for the caller, or for another
account when the caller holds ``manage_permissions``. SetPermissions replaces
the type and the links that type requires. The permission list is the one
stored for the type. Those four lists stay as they are.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from gaia.client import GaiaClient, GaiaError

from apollo.accounts import failure, submitted_email

_SESSION = timedelta(hours=12)
_TYPES = frozenset({"member", "officer", "reviewer", "admin"})
_PERMISSION_FIELDS = frozenset({"user_type", "practice_name", "timezone", "patient_ids"})
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_PERMISSION_ERRORS = {
    "coverage_member": (409, "account_in_use", "This member has a coverage row, so the type stays member."),
    "patients_are_members": (400, "invalid_permissions", "Each patient is a member account."),
    "users_user_type_fkey": (400, "invalid_permissions", "Choose a user type."),
    "users_user_type_present": (400, "invalid_permissions", "Choose a user type."),
    "users_timezone_iana": (400, "invalid_permissions", "Enter an IANA timezone."),
    "users_type_fields": (400, "invalid_permissions", "Enter the links this user type uses."),
    "patients_user_type": (400, "invalid_permissions", "Enter the links this user type uses."),
    "patients_patient_ids": (400, "invalid_permissions", "Enter the patient list for this user type."),
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def login(gaia: GaiaClient, body: object, *, now: datetime, token: str) -> tuple[int, dict[str, Any]]:
    """Return the new session, or 401 when the email is not registered."""
    email = submitted_email(body)
    if isinstance(email, tuple):
        return email
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id", "user_type", "disabled_at"],
                "filters": [{"column": "email", "op": "eq", "value": email}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return failure(401, "unknown_email", "No account uses this email.")
    account = _account(rows)
    if account is None:
        return failure(500, "internal_error", "The request could not be completed.")
    user_id, user_type = account
    disabled = _disabled(rows[0])
    if disabled is not None:
        return disabled
    permissions = _permissions(gaia, user_type)
    if isinstance(permissions, tuple):
        return permissions
    expires_at = (now.astimezone(timezone.utc) + _SESSION).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        gaia.update(
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "set": {
                    "token_hash": token_hash(token),
                    "token_expires_at": expires_at,
                    "session_revoked_at": None,
                },
                "require_count": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    return 200, {
        "token": token,
        "user_id": user_id,
        "user_type": user_type,
        "permissions": permissions,
        "expires_at": expires_at,
    }


def resolve_session(gaia: GaiaClient, authorization: str | None, *, now: datetime) -> tuple[int, dict[str, Any]]:
    """Return who this bearer token is, or 401 when the session cannot be used."""
    account = _session_user(gaia, authorization, now)
    if isinstance(account, tuple):
        return account
    return _profile(gaia, account)


def get_permissions(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any]]:
    """Read one account. The caller must be that account or hold ``manage_permissions``."""
    caller = _session_user(gaia, authorization, now)
    if isinstance(caller, tuple):
        return caller
    if caller["user_id"].lower() == user_id.lower():
        return _profile(gaia, caller)
    target = _user_by_id(gaia, user_id)
    if isinstance(target, tuple):
        return target
    codes = _permissions(gaia, caller["user_type"])
    if isinstance(codes, tuple):
        return codes
    if "manage_permissions" not in codes:
        return failure(403, "permission_denied", "You cannot view this account.")
    return _profile(gaia, target)


def set_permissions(
    gaia: GaiaClient,
    authorization: str | None,
    user_id: str,
    body: object,
    *,
    now: datetime,
) -> tuple[int, dict[str, Any]]:
    """Set the account's type and the links that type requires.

    The permission list is read from the type. A member who has coverage stays
    a member. Leaving officer or reviewer removes that account's patient list
    in the same transaction.
    """
    caller = _session_user(gaia, authorization, now)
    if isinstance(caller, tuple):
        return caller
    codes = _permissions(gaia, caller["user_type"])
    if isinstance(codes, tuple):
        return codes
    if "manage_permissions" not in codes:
        return failure(403, "permission_denied", "You cannot change permissions for this account.")
    fields = _permission_fields(body)
    if isinstance(fields, tuple):
        return fields
    target = _user_by_id(gaia, user_id)
    if isinstance(target, tuple):
        return target
    if fields["user_type"] != "member":
        covered = _has_coverage(gaia, user_id)
        if isinstance(covered, tuple):
            return covered
        if covered:
            return failure(409, "account_in_use", "This member has a coverage row, so the type stays member.")
    patient_ids = fields["patient_ids"]
    if patient_ids:
        known = _known_patients(gaia, patient_ids)
        if isinstance(known, tuple):
            return known
    current_patients = _patients_row(gaia, user_id)
    if isinstance(current_patients, tuple):
        return current_patients
    try:
        gaia.transaction(_permission_writes(user_id, fields, current_patients is not None))
    except GaiaError as exc:
        return _permission_error(exc)
    stored = _user_by_id(gaia, user_id)
    if isinstance(stored, tuple):
        return stored
    return _profile(gaia, stored)


def logout(gaia: GaiaClient, authorization: str | None, *, now: datetime) -> tuple[int, dict[str, Any] | None]:
    """Revoke the bearer token. The stored hash stays until the next login."""
    token = _bearer(authorization)
    if token is None:
        return _invalid()
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id", "token_expires_at", "session_revoked_at", "disabled_at"],
                "filters": [{"column": "token_hash", "op": "eq", "value": token_hash(token)}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None:
        return failure(500, "internal_error", "The request could not be completed.")
    if len(rows) != 1:
        return _invalid()
    disabled = _disabled(rows[0])
    if disabled is not None:
        return disabled
    if not _open_session(rows[0], now):
        return _invalid()
    user_id = rows[0].get("id")
    if not isinstance(user_id, str):
        return failure(500, "internal_error", "The request could not be completed.")
    try:
        gaia.update(
            {
                "table": "users",
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "set": {"session_revoked_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
                "require_count": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    return 204, None


def token_hash(token: str) -> str:
    """SHA-256 hex digest. Gaia stores and compares this, not the bearer token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _bearer(authorization: str | None) -> str | None:
    if authorization is None:
        return None
    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or token == "" or " " in token:
        return None
    return token


def _invalid() -> tuple[int, dict[str, Any]]:
    return failure(401, "session_invalid", "This session is not valid.")


def _session_user(
    gaia: GaiaClient,
    authorization: str | None,
    now: datetime,
) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    token = _bearer(authorization)
    if token is None:
        return _invalid()
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": [
                    "id",
                    "name",
                    "email",
                    "user_type",
                    "practice_name",
                    "timezone",
                    "token_expires_at",
                    "session_revoked_at",
                    "disabled_at",
                ],
                "filters": [{"column": "token_hash", "op": "eq", "value": token_hash(token)}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return _invalid()
    account = _current(rows, now)
    if account is None:
        return _invalid()
    return account


def _profile(gaia: GaiaClient, account: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    permissions = _permissions(gaia, account["user_type"])
    if isinstance(permissions, tuple):
        return permissions
    patient_ids = _patient_ids(gaia, account["user_id"])
    if isinstance(patient_ids, tuple):
        return patient_ids
    return 200, {**account, "permissions": permissions, "patient_ids": patient_ids}


def _user_by_id(gaia: GaiaClient, user_id: str) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id", "name", "email", "user_type", "practice_name", "timezone"],
                "filters": [{"column": "id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return failure(404, "unknown_user", "This account does not exist.")
    return _identity(rows[0])


def _current(rows: list[dict[str, Any]], now: datetime) -> dict[str, Any] | tuple[int, dict[str, Any]] | None:
    if len(rows) != 1:
        return failure(500, "internal_error", "The request could not be completed.")
    identity = _identity(rows[0])
    if isinstance(identity, tuple):
        return identity
    disabled = _disabled(rows[0])
    if disabled is not None:
        return disabled
    if not _open_session(rows[0], now):
        return None
    return identity


def _identity(row: dict[str, Any]) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    user_id = row.get("id")
    email = row.get("email")
    user_type = row.get("user_type")
    name = row.get("name")
    practice_name = row.get("practice_name")
    timezone_name = row.get("timezone")
    if not isinstance(user_id, str) or not isinstance(email, str):
        return failure(500, "internal_error", "The request could not be completed.")
    if user_type is not None and not isinstance(user_type, str):
        return failure(500, "internal_error", "The request could not be completed.")
    if not _optional_text(name) or not _optional_text(practice_name) or not _optional_text(timezone_name):
        return failure(500, "internal_error", "The request could not be completed.")
    return {
        "user_id": user_id,
        "name": name,
        "email": email,
        "user_type": user_type,
        "practice_name": practice_name,
        "timezone": timezone_name,
    }


def _disabled(row: dict[str, Any]) -> tuple[int, dict[str, Any]] | None:
    value = row.get("disabled_at")
    if value is None:
        return None
    if not isinstance(value, str):
        return failure(500, "internal_error", "The request could not be completed.")
    return failure(403, "account_disabled", "This account is disabled.")


def _open_session(row: dict[str, Any], now: datetime) -> bool:
    if row.get("session_revoked_at") is not None:
        return False
    expires = _timestamp(row.get("token_expires_at"))
    return expires is not None and now.astimezone(timezone.utc) < expires


def _permission_fields(body: object) -> dict[str, Any] | tuple[int, dict[str, Any]]:
    if not isinstance(body, dict):
        return failure(400, "invalid_permissions", "The request body must be an object.")
    unexpected = set(body) - _PERMISSION_FIELDS
    if unexpected:
        return failure(400, "invalid_permissions", f"unexpected field {sorted(unexpected)[0]}")
    raw_type = body.get("user_type")
    if not isinstance(raw_type, str) or raw_type.strip() not in _TYPES:
        return failure(400, "invalid_permissions", "Choose a user type.")
    user_type = raw_type.strip()
    if user_type == "officer":
        practice_name = _present_text(body.get("practice_name")) if "practice_name" in body else None
        if practice_name is None:
            return failure(400, "invalid_permissions", "Enter a practice name.")
        timezone_name = _present_text(body.get("timezone")) if "timezone" in body else None
        if timezone_name is None:
            return failure(400, "invalid_permissions", "Enter an IANA timezone.")
        if "patient_ids" not in body:
            return failure(400, "invalid_permissions", "Enter the patient list for this user type.")
        patient_ids = _patient_id_list(body.get("patient_ids"))
        if isinstance(patient_ids, tuple):
            return patient_ids
        return {
            "user_type": user_type,
            "practice_name": practice_name,
            "timezone": timezone_name,
            "patient_ids": patient_ids,
        }
    if "practice_name" in body or "timezone" in body:
        return failure(400, "invalid_permissions", "Only an officer has a practice name and a timezone.")
    if user_type == "reviewer":
        if "patient_ids" not in body:
            return failure(400, "invalid_permissions", "Enter the patient list for this user type.")
        patient_ids = _patient_id_list(body.get("patient_ids"))
        if isinstance(patient_ids, tuple):
            return patient_ids
        return {"user_type": user_type, "practice_name": None, "timezone": None, "patient_ids": patient_ids}
    if "patient_ids" in body:
        return failure(400, "invalid_permissions", "A member or an admin has no patient list.")
    return {"user_type": user_type, "practice_name": None, "timezone": None, "patient_ids": None}


def _patient_id_list(raw: object) -> list[str] | tuple[int, dict[str, Any]]:
    if not isinstance(raw, list):
        return failure(400, "invalid_permissions", "Enter the patient list for this user type.")
    patient_ids: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            return failure(400, "invalid_permissions", "Enter the patient list for this user type.")
        patient_id = item.strip().lower()
        if _UUID.fullmatch(patient_id) is None or patient_id in seen:
            return failure(400, "invalid_permissions", "Enter the patient list for this user type.")
        seen.add(patient_id)
        patient_ids.append(patient_id)
    return patient_ids


def _present_text(raw: object) -> str | None:
    if not isinstance(raw, str) or raw.strip() == "":
        return None
    return raw.strip()


def _has_coverage(gaia: GaiaClient, user_id: str) -> bool | tuple[int, dict[str, Any]]:
    try:
        found = gaia.select(
            {
                "table": "patient_health_coverage",
                "columns": ["patient_id"],
                "filters": [{"column": "patient_id", "op": "eq", "value": user_id}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None:
        return failure(500, "internal_error", "The request could not be completed.")
    return bool(rows)


def _known_patients(gaia: GaiaClient, patient_ids: list[str]) -> None | tuple[int, dict[str, Any]]:
    try:
        found = gaia.select(
            {
                "table": "users",
                "columns": ["id", "user_type"],
                "filters": [{"column": "id", "op": "in", "value": patient_ids}],
                "limit": 500,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None:
        return failure(500, "internal_error", "The request could not be completed.")
    types: dict[str, str] = {}
    for row in rows:
        patient_id = row.get("id")
        user_type = row.get("user_type")
        if not isinstance(patient_id, str) or not isinstance(user_type, str):
            return failure(500, "internal_error", "The request could not be completed.")
        types[patient_id.lower()] = user_type
    if set(patient_ids) - set(types):
        return failure(404, "unknown_user", "This patient does not exist.")
    if any(types[patient_id] != "member" for patient_id in patient_ids):
        return failure(400, "invalid_permissions", "Each patient is a member account.")
    return None


def _patients_row(gaia: GaiaClient, user_id: str) -> list[str] | None | tuple[int, dict[str, Any]]:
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
    rows = _rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return None
    patient_ids = rows[0].get("patient_ids")
    if not isinstance(patient_ids, list) or not all(isinstance(patient_id, str) for patient_id in patient_ids):
        return failure(500, "internal_error", "The request could not be completed.")
    return patient_ids


def _permission_writes(user_id: str, fields: dict[str, Any], has_list: bool) -> list[dict[str, Any]]:
    operations: list[dict[str, Any]] = [
        {
            "op": "update",
            "table": "users",
            "filters": [{"column": "id", "op": "eq", "value": user_id}],
            "set": {
                "user_type": fields["user_type"],
                "practice_name": fields["practice_name"],
                "timezone": fields["timezone"],
            },
            "require_count": 1,
        }
    ]
    patient_ids = fields["patient_ids"]
    if patient_ids is not None and not has_list:
        operations.append(
            {
                "op": "insert",
                "table": "patients",
                "rows": [{"doctor_id": user_id, "patient_ids": patient_ids}],
            }
        )
    elif patient_ids is not None:
        operations.append(
            {
                "op": "update",
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": user_id}],
                "set": {"patient_ids": patient_ids},
                "require_count": 1,
            }
        )
    elif has_list:
        operations.append(
            {
                "op": "delete",
                "table": "patients",
                "filters": [{"column": "doctor_id", "op": "eq", "value": user_id}],
                "require_count": 1,
            }
        )
    return operations


def _permission_error(exc: GaiaError) -> tuple[int, dict[str, Any]]:
    mapped = _PERMISSION_ERRORS.get(exc.constraint or "")
    if exc.status == 409 and exc.code == "constraint_violation" and mapped is not None:
        status, code, message = mapped
        return failure(status, code, message)
    return failure(500, "internal_error", "The request could not be completed.")


def _patient_ids(gaia: GaiaClient, user_id: str) -> list[str] | tuple[int, dict[str, Any]]:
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
    rows = _rows(found)
    if rows is None or len(rows) > 1:
        return failure(500, "internal_error", "The request could not be completed.")
    if not rows:
        return []
    patient_ids = rows[0].get("patient_ids")
    if not isinstance(patient_ids, list) or not all(isinstance(patient_id, str) for patient_id in patient_ids):
        return failure(500, "internal_error", "The request could not be completed.")
    return patient_ids


def _optional_text(value: object) -> bool:
    return value is None or isinstance(value, str)


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _permissions(gaia: GaiaClient, user_type: str | None) -> list[str] | tuple[int, dict[str, Any]]:
    if user_type is None:
        return []
    try:
        found = gaia.select(
            {
                "table": "permissions",
                "columns": ["permissions"],
                "filters": [{"column": "user_type", "op": "eq", "value": user_type}],
                "limit": 1,
            }
        )
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None or len(rows) != 1:
        return failure(500, "internal_error", "The request could not be completed.")
    codes = rows[0].get("permissions")
    if not isinstance(codes, list) or not all(isinstance(code, str) for code in codes):
        return failure(500, "internal_error", "The request could not be completed.")
    return codes


def _account(rows: list[dict[str, Any]]) -> tuple[str, str | None] | None:
    if len(rows) != 1:
        return None
    user_id = rows[0].get("id")
    user_type = rows[0].get("user_type")
    if not isinstance(user_id, str) or not (user_type is None or isinstance(user_type, str)):
        return None
    return user_id, user_type


def _rows(selected: object) -> list[dict[str, Any]] | None:
    if not isinstance(selected, dict):
        return None
    rows = selected.get("rows")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows
