"""Run one call as one database transaction under the caller's role.

The connection logs in as a role with no table grants. ``SET LOCAL ROLE``
picks ``apollo_svc`` or ``milo_svc`` for this transaction only. A refusal, a
``require_count`` mismatch, or a database error rolls every statement back.
The database message is not kept: its detail line can contain row values.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from gaia.allowlist import APOLLO, MILO
from gaia.auth import Caller
from gaia.sql import QueryError, Statement, build_delete, build_insert, build_select, build_update

_ROLE_FOR = {APOLLO: "apollo_svc", MILO: "milo_svc"}
_BUILDERS = {"select": build_select, "insert": build_insert, "update": build_update, "delete": build_delete}


class RowCountMismatch(Exception):
    """``require_count`` was set and the update matched a different number of rows.

    The transaction is rolled back. HTTP 409.
    """

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(f"require_count {expected} but updated {actual}")


class DatabaseRefusal(Exception):
    """PostgreSQL rejected the transaction. It is rolled back.

    ``sqlstate`` and ``constraint`` are the only details retained. HTTP 409
    when the state is a constraint failure; the HTTP layer reads ``sqlstate``
    for a bad value such as an invalid uuid.
    """

    def __init__(self, *, sqlstate: str | None, constraint: str | None) -> None:
        self.sqlstate = sqlstate
        self.constraint = constraint
        super().__init__(constraint or sqlstate or "database refused the transaction")


def execute(
    connection: Any,
    caller: Caller,
    operations: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Run ``operations`` in order and commit, or roll back and raise.

    A select or insert result is ``{"rows": [...]}``. An update or delete result
    is ``{"count": n}``. One operation is a select, insert, update, or delete call.
    """
    role = _ROLE_FOR.get(caller.service)
    if role is None or caller.role != role:
        raise QueryError("unknown role")
    if isinstance(operations, (str, bytes)) or not isinstance(operations, Sequence) or not operations:
        raise QueryError("operations must be a non-empty array")

    try:
        with connection.transaction():
            with connection.cursor() as cursor:
                cursor.execute(f'SET LOCAL ROLE "{role}"')
                results = [_operation(cursor, caller.service, operation) for operation in operations]
        return results
    except psycopg.Error as error:
        _rollback(connection)
        raise _refusal(error) from None


def _operation(cursor: Any, service: str, operation: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(operation, Mapping):
        raise QueryError("operation must be an object")
    kind = operation.get("op")
    builder = _BUILDERS.get(kind) if isinstance(kind, str) else None
    if builder is None:
        raise QueryError("op must be select, insert, update, or delete")
    body = {key: value for key, value in operation.items() if key != "op"}
    statement = builder(service, body)
    cursor.execute(statement.sql, _bind(statement))
    if kind in ("update", "delete"):
        return {"count": _updated(cursor, statement)}
    return {"rows": _records(cursor)}


def _updated(cursor: Any, statement: Statement) -> int:
    count = cursor.rowcount
    if statement.require_count is not None and count != statement.require_count:
        raise RowCountMismatch(statement.require_count, count)
    return count


def _records(cursor: Any) -> list[dict[str, Any]]:
    names = [column.name for column in cursor.description]
    return [{name: _json_value(value) for name, value in zip(names, row)} for row in cursor.fetchall()]


def _bind(statement: Statement) -> tuple[Any, ...]:
    casts = _casts(statement.sql)
    if len(casts) != len(statement.params):
        raise QueryError("parameter count does not match the statement")
    bound: list[Any] = []
    for cast, value in zip(casts, statement.params):
        if cast == "jsonb" and value is not None:
            bound.append(Jsonb(value))
        elif cast is not None and cast.endswith("[]") and value == []:
            # An empty Python list has no element type for the driver to dump.
            bound.append("{}")
        else:
            bound.append(value)
    return tuple(bound)


def _casts(sql: str) -> list[str | None]:
    casts: list[str | None] = []
    index = 0
    while True:
        at = sql.find("%s", index)
        if at < 0:
            return casts
        end = at + 2
        cast = None
        if sql.startswith("::", end):
            end += 2
            start = end
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "._[]"):
                end += 1
            cast = sql[start:end]
        casts.append(cast)
        index = end


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        text = value.astimezone(timezone.utc).isoformat()
        if text.endswith("+00:00"):
            return text[:-6] + "Z"
        return text
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value


def _refusal(error: psycopg.Error) -> DatabaseRefusal:
    constraint = error.diag.constraint_name if error.diag is not None else None
    return DatabaseRefusal(sqlstate=error.sqlstate, constraint=constraint)


def _rollback(connection: Any) -> None:
    try:
        connection.rollback()
    except Exception:
        return
