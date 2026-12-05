"""Tables and columns each caller may read or write.

The names here are the only identifiers Gaia will put into SQL. A name that is
absent is refused the same way as a name that does not exist, so a caller
learns nothing about tables or columns outside its grant. Milo's grant on
users omits the session columns; those are Apollo's.

Write access includes read access, matching the database grants. A write
column may appear in an insert. Primary keys are recorded so a later update
can refuse them in ``set``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum


class AllowlistError(Exception):
    """The service may not use this table or column."""


class ColumnType(Enum):
    UUID = "uuid"
    TEXT = "text"
    CITEXT = "citext"
    TEXT_ARRAY = "text[]"
    UUID_ARRAY = "uuid[]"
    DATE = "date"
    TIMESTAMPTZ = "timestamptz"
    JSONB = "jsonb"
    BOOLEAN = "boolean"
    INTEGER = "integer"


@dataclass(frozen=True)
class Column:
    name: str
    type: ColumnType
    primary_key: bool = False


APOLLO = "apollo"
MILO = "milo"

# Columns on users that hold the session. Milo's SELECT grant does not include them.
_SESSION_COLUMNS = frozenset({"token_hash", "token_expires_at", "session_revoked_at"})
# Apollo enforces disablement. Milo learns it from Apollo's refusal, not this column.
_HIDDEN_FROM_MILO = _SESSION_COLUMNS | frozenset({"disabled_at"})

_TABLES: dict[str, tuple[Column, ...]] = {
    "permissions": (
        Column("user_type", ColumnType.TEXT, primary_key=True),
        Column("permissions", ColumnType.TEXT_ARRAY),
    ),
    "users": (
        Column("id", ColumnType.UUID, primary_key=True),
        Column("name", ColumnType.TEXT),
        Column("email", ColumnType.CITEXT),
        Column("user_type", ColumnType.TEXT),
        Column("practice_name", ColumnType.TEXT),
        Column("timezone", ColumnType.TEXT),
        Column("token_hash", ColumnType.TEXT),
        Column("token_expires_at", ColumnType.TIMESTAMPTZ),
        Column("session_revoked_at", ColumnType.TIMESTAMPTZ),
        Column("disabled_at", ColumnType.TIMESTAMPTZ),
        Column("created_at", ColumnType.TIMESTAMPTZ),
    ),
    "patient_health_coverage": (
        Column("coverage_id", ColumnType.UUID, primary_key=True),
        Column("patient_id", ColumnType.UUID),
        Column("health_plan_name", ColumnType.TEXT),
        Column("health_plan_id", ColumnType.TEXT),
        Column("coverage_start", ColumnType.DATE),
        Column("coverage_end", ColumnType.DATE),
        Column("coverage_rules", ColumnType.TEXT),
        Column("is_primary", ColumnType.BOOLEAN),
    ),
    "patients": (
        Column("doctor_id", ColumnType.UUID, primary_key=True),
        Column("patient_ids", ColumnType.UUID_ARRAY),
    ),
    "requests": (
        Column("id", ColumnType.UUID, primary_key=True),
        Column("patient_id", ColumnType.UUID),
        Column("requester_id", ColumnType.UUID),
        Column("practice_name", ColumnType.TEXT),
        Column("procedures", ColumnType.JSONB),
        Column("diagnosis", ColumnType.TEXT),
        Column("date_of_service", ColumnType.DATE),
        Column("coverage_id", ColumnType.UUID),
        Column("coverage_note", ColumnType.TEXT),
        Column("requester_notes", ColumnType.TEXT),
        Column("approval_status", ColumnType.TEXT),
        Column("assigned_to", ColumnType.UUID),
        Column("assigned_at", ColumnType.TIMESTAMPTZ),
        Column("last_reviewed_by", ColumnType.UUID),
        Column("last_reviewed_at", ColumnType.TIMESTAMPTZ),
        Column("version", ColumnType.INTEGER),
        Column("idempotency_key", ColumnType.TEXT),
        Column("created_at", ColumnType.TIMESTAMPTZ),
        Column("updated_at", ColumnType.TIMESTAMPTZ),
    ),
    "request_workflows": (
        Column("snapshot_id", ColumnType.UUID, primary_key=True),
        Column("request_id", ColumnType.UUID),
        Column("version", ColumnType.INTEGER),
        Column("action", ColumnType.TEXT),
        Column("actor_kind", ColumnType.TEXT),
        Column("changed_by", ColumnType.UUID),
        Column("changed_by_name", ColumnType.TEXT),
        Column("changed_by_email", ColumnType.TEXT),
        Column("changed_at", ColumnType.TIMESTAMPTZ),
        Column("request_record", ColumnType.JSONB),
        Column("editor_notes", ColumnType.TEXT),
    ),
}


def _names(columns: tuple[Column, ...]) -> frozenset[str]:
    return frozenset(column.name for column in columns)


def _without(columns: tuple[Column, ...], hidden: frozenset[str]) -> frozenset[str]:
    return frozenset(column.name for column in columns if column.name not in hidden)


_ALL = {name: _names(columns) for name, columns in _TABLES.items()}

# read, write. write is empty when the service may only select.
_GRANTS: dict[tuple[str, str], tuple[frozenset[str], frozenset[str]]] = {
    (APOLLO, "permissions"): (_ALL["permissions"], _ALL["permissions"]),
    (APOLLO, "users"): (_ALL["users"], _ALL["users"]),
    (APOLLO, "patients"): (_ALL["patients"], _ALL["patients"]),
    (APOLLO, "patient_health_coverage"): (_ALL["patient_health_coverage"], _ALL["patient_health_coverage"]),
    (MILO, "patient_health_coverage"): (_ALL["patient_health_coverage"], frozenset()),
    (MILO, "patients"): (_ALL["patients"], frozenset()),
    (MILO, "users"): (_without(_TABLES["users"], _HIDDEN_FROM_MILO), frozenset()),
    (MILO, "requests"): (_ALL["requests"], _ALL["requests"]),
    (MILO, "request_workflows"): (_ALL["request_workflows"], _ALL["request_workflows"]),
}


def _grant(service: str, table: str) -> tuple[frozenset[str], frozenset[str]]:
    if service not in (APOLLO, MILO):
        raise AllowlistError(f"unknown service {service}")
    try:
        return _GRANTS[(service, table)]
    except KeyError:
        raise AllowlistError(f"{service} cannot use table {table}") from None


def _visible(service: str, table: str, *, write: bool) -> tuple[Column, ...]:
    readable, writable = _grant(service, table)
    allowed = writable if write else readable
    if write and not writable:
        raise AllowlistError(f"{service} cannot write table {table}")
    return tuple(column for column in _TABLES[table] if column.name in allowed)


_DELETES = frozenset({(APOLLO, "patients"), (APOLLO, "users"), (APOLLO, "patient_health_coverage")})
_APPEND_ONLY = frozenset({"request_workflows"})


def update_table(service: str, table: str) -> None:
    """Raise unless this service may update rows in the table.

    Append-only tables such as ``request_workflows`` accept inserts only.
    """
    _visible(service, table, write=True)
    if table in _APPEND_ONLY:
        raise AllowlistError(f"{table} is append-only and cannot be updated")


def delete_table(service: str, table: str) -> None:
    """Raise unless this service may delete rows from the table.

    Apollo may delete a ``patients`` row, a ``users`` row, or a coverage row.
    No service may delete a request, a workflow row, or a permission list.
    """
    if service not in (APOLLO, MILO):
        raise AllowlistError(f"unknown service {service}")
    if (service, table) not in _DELETES:
        raise AllowlistError(f"{service} cannot delete table {table}")


def tables(service: str) -> tuple[str, ...]:
    """Tables this service may read, in schema order."""
    if service not in (APOLLO, MILO):
        raise AllowlistError(f"unknown service {service}")
    return tuple(name for name in _TABLES if (service, name) in _GRANTS)


def read_columns(service: str, table: str) -> tuple[Column, ...]:
    """Columns this service may select, in schema order."""
    return _visible(service, table, write=False)


def write_columns(service: str, table: str) -> tuple[Column, ...]:
    """Columns this service may insert, in schema order."""
    return _visible(service, table, write=True)


def columns(service: str, table: str, names: Sequence[str], *, write: bool = False) -> tuple[Column, ...]:
    """Resolve requested column names in the caller's order.

    An empty list, a duplicate, or a name outside the grant raises AllowlistError.
    """
    if not names:
        raise AllowlistError("at least one column is required")
    if len(names) != len(set(names)):
        raise AllowlistError("duplicate column")
    by_name = {column.name: column for column in _visible(service, table, write=write)}
    resolved: list[Column] = []
    for name in names:
        try:
            resolved.append(by_name[name])
        except KeyError:
            raise AllowlistError(f"{service} cannot use column {table}.{name}") from None
    return tuple(resolved)


def primary_key(service: str, table: str) -> tuple[str, ...]:
    """Primary-key column names for a table this service may read."""
    return tuple(column.name for column in read_columns(service, table) if column.primary_key)
