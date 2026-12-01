"""Log in.

The call is unauthenticated. A known email, including an account with no
user type, replaces the previous session. The database stores the SHA-256
hash, the expiry twelve hours out, and a cleared ``session_revoked_at``.
The plaintext token is returned once and is not logged.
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
                "columns": ["id", "user_type"],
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
                    "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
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
