"""Build select, insert, update, and delete statements.

Identifiers come from the allowlist and are quoted. Values are parameters, so
a filter value is never concatenated into the SQL text. ``require_count`` is
carried on the statement for the executor: when the updated row count differs,
that statement's transaction rolls back.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from gaia.allowlist import Column, ColumnType, columns, delete_table, read_columns, write_columns

_SCHEMA = "app"
_LIMIT_MAX = 500

_COMPARE = {
    "eq": "=",
    "neq": "<>",
    "lt": "<",
    "lte": "<=",
    "gt": ">",
    "gte": ">=",
}
_PRESENCE = {"is_null": "IS NULL", "is_not_null": "IS NOT NULL"}

# citext is installed in public. The other casts are built-in.
_CAST = {
    ColumnType.UUID: "uuid",
    ColumnType.TEXT: "text",
    ColumnType.CITEXT: "public.citext",
    ColumnType.TEXT_ARRAY: "text[]",
    ColumnType.UUID_ARRAY: "uuid[]",
    ColumnType.DATE: "date",
    ColumnType.TIMESTAMPTZ: "timestamptz",
    ColumnType.JSONB: "jsonb",
    ColumnType.BOOLEAN: "boolean",
}


class QueryError(Exception):
    """The statement is not one Gaia will run. HTTP 400."""


@dataclass(frozen=True)
class Statement:
    sql: str
    params: tuple[object, ...]
    require_count: int | None = None


def build_select(service: str, body: Mapping[str, object]) -> Statement:
    """Select rows. ``limit`` is required and at most 500. ``offset`` defaults to 0."""
    _expect_keys(body, {"table", "columns", "filters", "order_by", "limit", "offset"})
    table = _table_name(body)
    selected = columns(service, table, _string_list(body.get("columns"), "columns"))
    where, params = _filters(service, table, body.get("filters", []))
    order = _order_by(service, table, body.get("order_by", []))
    limit = _whole_number(body.get("limit"), name="limit", minimum=1, maximum=_LIMIT_MAX)
    offset = _whole_number(body.get("offset", 0), name="offset", minimum=0, maximum=None)

    sql = f"SELECT {_column_list(selected)} FROM {_qualified(table)}"
    if where:
        sql += f" WHERE {where}"
    if order:
        sql += f" ORDER BY {order}"
    sql += " LIMIT %s OFFSET %s"
    return Statement(sql, (*params, limit, offset))


def build_insert(service: str, body: Mapping[str, object]) -> Statement:
    """Insert rows and return every readable column, including database defaults."""
    _expect_keys(body, {"table", "rows"})
    table = _table_name(body)
    rows = body.get("rows")
    if not isinstance(rows, list) or not rows:
        raise QueryError("rows must be a non-empty array")
    parsed = [_row(service, table, row) for row in rows]
    names = set(parsed[0])
    if any(set(row) != names for row in parsed):
        raise QueryError("every row must set the same columns")
    # Schema order, so two equivalent requests produce the same statement.
    ordered = _schema_order(service, table, tuple(names))
    params: list[object] = []
    values: list[str] = []
    for row in parsed:
        params.extend(row[column.name] for column in ordered)
        values.append(f"({', '.join(_placeholder(column) for column in ordered)})")
    returning = _column_list(read_columns(service, table))
    sql = (
        f"INSERT INTO {_qualified(table)} ({_column_list(ordered)}) "
        f"VALUES {', '.join(values)} RETURNING {returning}"
    )
    return Statement(sql, tuple(params))


def build_update(service: str, body: Mapping[str, object]) -> Statement:
    """Update rows chosen by filters. A primary key or created_at in ``set`` is refused.

    ``steps`` may be set. The database rejects a new array that does not start
    with the stored steps. ``require_count`` is not applied here.
    """
    _expect_keys(body, {"table", "filters", "set", "require_count"})
    table = _table_name(body)
    if "filters" not in body or not body["filters"]:
        raise QueryError("filters are required")
    where, where_params = _filters(service, table, body["filters"])
    assignments, set_params = _assignments(service, table, body.get("set"))
    require_count = None
    if "require_count" in body:
        require_count = _whole_number(body["require_count"], name="require_count", minimum=0, maximum=None)
    sql = f"UPDATE {_qualified(table)} SET {assignments} WHERE {where}"
    return Statement(sql, (*set_params, *where_params), require_count)


def build_delete(service: str, body: Mapping[str, object]) -> Statement:
    """Delete rows chosen by filters. Apollo may delete a patient list or an account.

    ``require_count`` is not applied here. A delete without filters is refused,
    so a request cannot remove every list.
    """
    _expect_keys(body, {"table", "filters", "require_count"})
    table = _table_name(body)
    delete_table(service, table)
    if "filters" not in body or not body["filters"]:
        raise QueryError("filters are required")
    where, params = _filters(service, table, body["filters"])
    require_count = None
    if "require_count" in body:
        require_count = _whole_number(body["require_count"], name="require_count", minimum=0, maximum=None)
    sql = f"DELETE FROM {_qualified(table)} WHERE {where}"
    return Statement(sql, params, require_count)


def _table_name(body: Mapping[str, object]) -> str:
    table = body.get("table")
    if not isinstance(table, str) or table == "":
        raise QueryError("table is required")
    return table


def _filters(service: str, table: str, raw: object) -> tuple[str, tuple[object, ...]]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise QueryError("filters must be an array")
    clauses: list[str] = []
    params: list[object] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise QueryError("filter must be an object")
        _expect_keys(item, {"column", "op", "value"})
        name = item.get("column")
        op = item.get("op")
        if not isinstance(name, str) or not isinstance(op, str):
            raise QueryError("filter column and op are required")
        column = columns(service, table, [name])[0]
        if op in _PRESENCE:
            if "value" in item:
                raise QueryError(f"{op} does not take a value")
            clauses.append(f"{_ident(column.name)} {_PRESENCE[op]}")
            continue
        if op not in _COMPARE and op != "in":
            raise QueryError(f"unknown operator {op}")
        if "value" not in item or item["value"] is None:
            raise QueryError(f"{op} requires a value")
        if op == "in":
            value = item["value"]
            if not isinstance(value, list) or any(item is None for item in value):
                raise QueryError("in requires an array of values")
            clauses.append(f"{_ident(column.name)} = ANY({_array_placeholder(column)})")
            params.append(value)
            continue
        clauses.append(f"{_ident(column.name)} {_COMPARE[op]} {_placeholder(column)}")
        params.append(item["value"])
    return " AND ".join(clauses), tuple(params)


def _order_by(service: str, table: str, raw: object) -> str:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise QueryError("order_by must be an array")
    if not raw:
        return ""
    pieces: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise QueryError("order_by entry must be an object")
        _expect_keys(item, {"column", "dir"})
        name = item.get("column")
        direction = item.get("dir")
        if not isinstance(name, str):
            raise QueryError("order_by column is required")
        if direction not in ("asc", "desc"):
            raise QueryError("order_by dir must be asc or desc")
        if name in seen:
            raise QueryError("duplicate order_by column")
        seen.add(name)
        column = columns(service, table, [name])[0]
        pieces.append(f"{_ident(column.name)} {direction.upper()}")
    return ", ".join(pieces)


def _row(service: str, table: str, raw: object) -> dict[str, object]:
    if not isinstance(raw, Mapping) or not raw:
        raise QueryError("each row must set at least one column")
    if not all(isinstance(name, str) for name in raw):
        raise QueryError("column names must be strings")
    columns(service, table, list(raw), write=True)
    return dict(raw)


def _schema_order(service: str, table: str, names: Sequence[str]) -> tuple[Column, ...]:
    chosen = {column.name for column in columns(service, table, names, write=True)}
    return tuple(column for column in write_columns(service, table) if column.name in chosen)


def _assignments(service: str, table: str, raw: object) -> tuple[str, tuple[object, ...]]:
    if not isinstance(raw, Mapping) or not raw:
        raise QueryError("set must name at least one column")
    if not all(isinstance(name, str) for name in raw):
        raise QueryError("column names must be strings")
    resolved = _schema_order(service, table, list(raw))
    pieces: list[str] = []
    params: list[object] = []
    for column in resolved:
        if column.primary_key:
            raise QueryError("a primary key cannot be updated")
        if column.name == "created_at":
            raise QueryError("created_at cannot be updated")
        pieces.append(f"{_ident(column.name)} = {_placeholder(column)}")
        params.append(raw[column.name])
    return ", ".join(pieces), tuple(params)


def _string_list(raw: object, name: str) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise QueryError(f"{name} must be an array of strings")
    return raw


def _whole_number(value: object, *, name: str, minimum: int, maximum: int | None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise QueryError(f"{name} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        if maximum is None:
            raise QueryError(f"{name} must be at least {minimum}")
        raise QueryError(f"{name} must be from {minimum} through {maximum}")
    return value


def _expect_keys(body: Mapping[str, object], allowed: set[str]) -> None:
    unexpected = set(body) - allowed
    if unexpected:
        raise QueryError(f"unexpected field {sorted(unexpected)[0]}")


def _placeholder(column: Column) -> str:
    return f"%s::{_CAST[column.type]}"


def _array_placeholder(column: Column) -> str:
    return f"%s::{_CAST[column.type]}[]"


def _qualified(table: str) -> str:
    return f"{_ident(_SCHEMA)}.{_ident(table)}"


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _ident_list(names: Sequence[str]) -> str:
    return ", ".join(_ident(name) for name in names)


def _column_list(columns_: Sequence[Column]) -> str:
    return _ident_list(tuple(column.name for column in columns_))
