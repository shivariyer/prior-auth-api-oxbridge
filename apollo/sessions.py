"""Log in, resolve a session, and read an account.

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
account when the caller holds ``manage_permissions``.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from gaia.client import GaiaClient, GaiaError

from apollo.accounts import failure, submitted_email

_SESSION = timedelta(hours=12)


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
                    "patient_id",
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
                "columns": ["id", "name", "email", "user_type", "patient_id", "practice_name", "timezone"],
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
    patient_id = row.get("patient_id")
    practice_name = row.get("practice_name")
    timezone_name = row.get("timezone")
    if not isinstance(user_id, str) or not isinstance(email, str):
        return failure(500, "internal_error", "The request could not be completed.")
    if user_type is not None and not isinstance(user_type, str):
        return failure(500, "internal_error", "The request could not be completed.")
    if not _optional_text(name) or not _optional_text(patient_id):
        return failure(500, "internal_error", "The request could not be completed.")
    if not _optional_text(practice_name) or not _optional_text(timezone_name):
        return failure(500, "internal_error", "The request could not be completed.")
    return {
        "user_id": user_id,
        "name": name,
        "email": email,
        "user_type": user_type,
        "patient_id": patient_id,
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
