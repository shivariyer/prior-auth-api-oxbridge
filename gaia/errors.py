"""Map a failed call to the shared error body.

The body is ``{"error": {"code", "message", "issues"}}``. A constraint failure
also has ``error.constraint``, the database constraint name. Messages are
fixed sentences or the statement checks in ``QueryError``. A database message
is never copied: its detail line can contain row values. An allowlist refusal
uses one message for an unknown name and a hidden name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import psycopg

from gaia.allowlist import AllowlistError
from gaia.auth import AuthenticationError
from gaia.sql import QueryError
from gaia.tx import DatabaseRefusal, RowCountMismatch

_SHAPE = {"at least one column is required", "duplicate column"}


@dataclass(frozen=True)
class ErrorResponse:
    """An HTTP status and the JSON body that goes with it."""

    status: int
    body: dict[str, Any]


def error_response(exc: BaseException) -> ErrorResponse:
    """The response for a failure. Unknown failures carry no exception text."""
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return _rejected("The request body is not valid JSON.")
    if isinstance(exc, AuthenticationError):
        return _error(401, "service_credential_rejected", "The service credential is missing or does not match.")
    if isinstance(exc, AllowlistError):
        message = str(exc) if str(exc) in _SHAPE else "Unknown table or column."
        return _rejected(message)
    if isinstance(exc, QueryError):
        return _rejected(str(exc))
    if isinstance(exc, RowCountMismatch):
        return _error(409, "row_count_mismatch", "The number of updated rows did not match require_count.")
    if isinstance(exc, DatabaseRefusal):
        return _database(exc.sqlstate, exc.constraint)
    if isinstance(exc, psycopg.Error):
        constraint = exc.diag.constraint_name if exc.diag is not None else None
        return _database(exc.sqlstate, constraint)
    return _error(500, "internal_error", "The request could not be completed.")


def _database(sqlstate: str | None, constraint: str | None) -> ErrorResponse:
    if sqlstate is not None and sqlstate.startswith("23"):
        return _error(
            409,
            "constraint_violation",
            "The statement violates a constraint.",
            constraint=constraint,
        )
    if sqlstate is not None and sqlstate.startswith("22"):
        return _rejected("A value has the wrong type or shape.")
    return _error(500, "internal_error", "The request could not be completed.")


def _rejected(message: str) -> ErrorResponse:
    return _error(400, "gaia_rejected", message)


def _error(status: int, code: str, message: str, *, constraint: str | None = None) -> ErrorResponse:
    error: dict[str, Any] = {"code": code, "message": message, "issues": []}
    if status == 409 and code == "constraint_violation":
        error["constraint"] = constraint
    return ErrorResponse(status, {"error": error})
