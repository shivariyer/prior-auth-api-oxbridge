"""Session, identifier, and Gaia row helpers shared by submit and view.

Neither filing rules nor a projection live here. Both operations resolve the
caller before they read a body or a query, and both read rows back from Gaia.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any

from gaia.client import GaiaClient, GaiaError

from milo.apollo import ApolloClient, ApolloError
from milo.errors import failure

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_PAGE = 500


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


def _bearer(authorization: str | None) -> str | None:
    """The token from an ``Authorization: Bearer`` header, or ``None``."""
    if authorization is None:
        return None
    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or token == "" or " " in token:
        return None
    return token


def _rows(selected: object) -> list[dict[str, Any]] | None:
    """The rows of a Gaia select, or ``None`` when the result is not that shape."""
    if not isinstance(selected, dict):
        return None
    rows = selected.get("rows")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows


def _select(
    gaia: GaiaClient,
    table: str,
    columns: list[str],
    filters: list[dict[str, Any]],
    *,
    limit: int,
    offset: int = 0,
    order_by: list[dict[str, str]] | None = None,
) -> list[dict[str, Any]] | tuple[int, dict[str, Any]]:
    """Rows from one Gaia select, or 500 when the response is not a row list."""
    body: dict[str, Any] = {"table": table, "columns": columns, "filters": filters, "limit": limit}
    if offset:
        body["offset"] = offset
    if order_by:
        body["order_by"] = order_by
    try:
        found = gaia.select(body)
    except GaiaError:
        return failure(500, "internal_error", "The request could not be completed.")
    rows = _rows(found)
    if rows is None:
        return failure(500, "internal_error", "The request could not be completed.")
    return rows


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


def _stamp(now: datetime) -> str:
    """``now`` as a UTC timestamp with a ``Z``."""
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _text(value: object) -> str | None:
    """A trimmed string, or ``None`` when it is blank or not text."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if stripped == "":
        return None
    return stripped


def _lower(value: object) -> str | None:
    """A lowercase id, or ``None`` when the value is not text."""
    if not isinstance(value, str):
        return None
    return value.strip().lower()
