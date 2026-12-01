"""Command line for a running Gaia.

``tables`` and ``describe`` show the allowlist for the chosen service. The
other commands call the HTTP API. Tokens and request bodies are not printed
when a call fails.

    docker compose up --build
    export GAIA_MILO_TOKEN=local-milo-token
    python -m gaia.cli tables
    python -m gaia.cli select requests --limit 20
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TextIO

from gaia.allowlist import MILO, AllowlistError, read_columns, tables, write_columns
from gaia.auth import APOLLO_TOKEN_ENV, MILO_TOKEN_ENV

_URL_ENV = "GAIA_URL"
_SERVICE_ENV = "GAIA_SERVICE"
_OPS = {"eq", "neq", "lt", "lte", "gt", "gte", "in", "is_null", "is_not_null"}
_PRESENCE = {"is_null", "is_not_null"}
Opener = Callable[..., Any]


class UsageError(Exception):
    """The command line itself is wrong."""


class CallError(Exception):
    """Gaia refused the call. ``body`` is the shared error body."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status = status
        self.body = body
        super().__init__(body.get("error", {}).get("code", "call failed"))


class Client:
    """One service credential and the Gaia base URL."""

    def __init__(self, base_url: str, service: str, token: str, opener: Opener = urllib.request.urlopen) -> None:
        self.base_url = base_url.rstrip("/")
        self.service = service
        self.token = token
        self.opener = opener

    def health(self) -> Any:
        return self._call("GET", "/healthz", None)

    def call(self, path: str, body: Mapping[str, Any]) -> Any:
        return self._call("POST", path, body)

    def _call(self, method: str, path: str, body: Mapping[str, Any] | None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        if body is not None:
            request.add_header("Authorization", f"Bearer {self.token}")
            request.add_header("X-Actor-Service", self.service)
            request.add_header("Content-Type", "application/json")
        try:
            with self.opener(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise CallError(error.code, _error_body(error)) from None
        except urllib.error.URLError as error:
            raise CallError(0, {"error": {"code": "unavailable", "message": "Gaia is not reachable.", "issues": []}}) from error


def main(
    argv: Sequence[str] | None = None,
    *,
    opener: Opener = urllib.request.urlopen,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    try:
        args = _parser().parse_args(list(argv) if argv is not None else None)
        _run(args, opener, out)
    except UsageError as exc:
        print(str(exc), file=err)
        return 2
    except CallError as exc:
        json.dump(exc.body, err)
        print(file=err)
        return 1
    except AllowlistError:
        print("Unknown table or column.", file=err)
        return 1
    return 0


def _run(args: argparse.Namespace, opener: Opener, out: TextIO) -> None:
    if args.command == "tables":
        _print_tables(args.service, args.json, out)
        return
    if args.command == "describe":
        _print_describe(args.service, args.table, args.json, out)
        return
    client = _client(args, opener)
    if args.command == "health":
        _emit(client.health(), out, as_json=True)
        return
    if args.command == "select":
        _emit(client.call("/v1/rows/select", _select_body(args)), out, as_json=args.json)
        return
    if args.command == "insert":
        _emit(client.call("/v1/rows/insert", {"table": args.table, "rows": _rows(args.file)}), out, as_json=args.json)
        return
    if args.command == "update":
        _emit(client.call("/v1/rows/update", _update_body(args)), out, as_json=args.json)
        return
    if args.command == "delete":
        _emit(client.call("/v1/rows/delete", _delete_body(args)), out, as_json=args.json)
        return
    if args.command == "transaction":
        _emit(client.call("/v1/transactions", {"operations": _operations(args.file)}), out, as_json=args.json)
        return
    raise UsageError(f"unknown command {args.command}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m gaia.cli",
        description="Call a running Gaia. tables and describe use the allowlist; the other commands use HTTP.",
        epilog=(
            "Start the local stack with docker compose up --build. "
            "Its tokens are local-apollo-token and local-milo-token."
        ),
    )
    parser.add_argument("--url", default=os.environ.get(_URL_ENV, "http://127.0.0.1:8080"))
    parser.add_argument("--service", choices=("apollo", "milo"), default=os.environ.get(_SERVICE_ENV, MILO))
    parser.add_argument("--token", help="Defaults to GAIA_APOLLO_TOKEN or GAIA_MILO_TOKEN for --service.")
    parser.add_argument("--json", action="store_true", help="Print the response JSON.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("health", help="Check that the Gaia process is up.")
    commands.add_parser("tables", help="List the tables this service may use.")

    describe = commands.add_parser("describe", help="Show the columns of one table.")
    describe.add_argument("table")

    select = commands.add_parser("select", help="Select rows.")
    select.add_argument("table")
    select.add_argument("--columns", help="Comma-separated. Defaults to every readable column.")
    select.add_argument("--where", action="append", default=[], help="column=op:value. Repeat for more filters.")
    select.add_argument("--order", action="append", default=[], help="column:asc or column:desc.")
    select.add_argument("--limit", type=int, default=50)
    select.add_argument("--offset", type=int, default=0)

    insert = commands.add_parser("insert", help="Insert rows from a JSON file.")
    insert.add_argument("table")
    insert.add_argument("--file", required=True, help="A JSON object, or an array of objects.")

    update = commands.add_parser("update", help="Update rows chosen by filters.")
    update.add_argument("table")
    update.add_argument("--set", dest="assignments", action="append", required=True, help="column=value. Repeat to set more.")
    update.add_argument("--where", action="append", required=True, help="column=op:value. At least one filter is required.")
    update.add_argument("--require-count", type=int)

    delete = commands.add_parser("delete", help="Delete rows chosen by filters.")
    delete.add_argument("table")
    delete.add_argument("--where", action="append", required=True, help="column=op:value. At least one filter is required.")
    delete.add_argument("--require-count", type=int)

    transaction = commands.add_parser("transaction", help="Run select, insert, update, and delete operations in one transaction.")
    transaction.add_argument("--file", required=True, help="A JSON array of operations, or an object with an operations array.")
    return parser


def _client(args: argparse.Namespace, opener: Opener) -> Client:
    token = args.token or os.environ.get(APOLLO_TOKEN_ENV if args.service == "apollo" else MILO_TOKEN_ENV)
    if not token:
        name = APOLLO_TOKEN_ENV if args.service == "apollo" else MILO_TOKEN_ENV
        raise UsageError(f"missing {name}")
    return Client(args.url, args.service, token, opener)


def _select_body(args: argparse.Namespace) -> dict[str, Any]:
    if args.columns:
        columns = [name.strip() for name in args.columns.split(",") if name.strip()]
    else:
        columns = [column.name for column in read_columns(args.service, args.table)]
    body: dict[str, Any] = {
        "table": args.table,
        "columns": columns,
        "filters": [_where(text) for text in args.where],
        "order_by": [_order(text) for text in args.order],
        "limit": args.limit,
        "offset": args.offset,
    }
    return body


def _update_body(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {
        "table": args.table,
        "filters": [_where(text) for text in args.where],
        "set": _assignments(args.assignments),
    }
    if args.require_count is not None:
        body["require_count"] = args.require_count
    return body


def _delete_body(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {
        "table": args.table,
        "filters": [_where(text) for text in args.where],
    }
    if args.require_count is not None:
        body["require_count"] = args.require_count
    return body


def _where(text: str) -> dict[str, Any]:
    if "=" not in text:
        raise UsageError("where must look like column=op:value")
    column, rest = text.split("=", 1)
    if column == "" or rest == "":
        raise UsageError("where must look like column=op:value")
    op, separator, raw = rest.partition(":")
    if op not in _OPS:
        raise UsageError(f"unknown operator {op}")
    if op in _PRESENCE:
        if separator:
            raise UsageError(f"{op} does not take a value")
        return {"column": column, "op": op}
    if not separator:
        raise UsageError(f"{op} requires a value")
    if op == "in":
        parts = [part.strip() for part in raw.split(",")]
        if not parts or any(part == "" for part in parts):
            raise UsageError("in requires a comma-separated list")
        return {"column": column, "op": op, "value": [_scalar(part) for part in parts]}
    return {"column": column, "op": op, "value": _scalar(raw)}


def _order(text: str) -> dict[str, str]:
    column, separator, direction = text.partition(":")
    if column == "":
        raise UsageError("order must look like column:asc")
    if not separator:
        direction = "asc"
    if direction not in ("asc", "desc"):
        raise UsageError("order direction must be asc or desc")
    return {"column": column, "dir": direction}


def _assignments(pairs: Sequence[str]) -> dict[str, Any]:
    assigned: dict[str, Any] = {}
    for pair in pairs:
        if "=" not in pair:
            raise UsageError("set must look like column=value")
        column, value = pair.split("=", 1)
        if column == "" or column in assigned:
            raise UsageError("set must name each column once")
        assigned[column] = _scalar(value)
    return assigned


def _scalar(value: str) -> Any:
    if value == "null":
        return None
    if value == "true":
        return True
    if value == "false":
        return False
    if value[:1] in "[{":
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise UsageError("the value is not valid JSON") from exc
    return value


def _rows(path: str) -> list[Any]:
    loaded = _load_json(path)
    if isinstance(loaded, dict):
        return [loaded]
    if isinstance(loaded, list) and loaded and all(isinstance(row, dict) for row in loaded):
        return loaded
    raise UsageError("the insert file must be an object or an array of objects")


def _operations(path: str) -> list[Any]:
    loaded = _load_json(path)
    if isinstance(loaded, dict) and "operations" in loaded:
        loaded = loaded["operations"]
    if isinstance(loaded, list) and loaded:
        return loaded
    raise UsageError("the transaction file must contain an operations array")


def _load_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise UsageError(f"no such file {path}") from None
    except json.JSONDecodeError:
        raise UsageError("the file is not valid JSON") from None


def _print_tables(service: str, as_json: bool, out: TextIO) -> None:
    described = [_table_info(service, name) for name in tables(service)]
    if as_json:
        _emit(described, out, as_json=True)
        return
    rows = [{"table": item["table"], "read": str(len(item["read"])), "write": str(len(item["write"]))} for item in described]
    _emit(rows, out, as_json=False)


def _print_describe(service: str, table: str, as_json: bool, out: TextIO) -> None:
    info = _table_info(service, table)
    if as_json:
        _emit(info, out, as_json=True)
        return
    writable = set(info["write"])
    rows = []
    for column in read_columns(service, table):
        access = "read write" if column.name in writable else "read"
        key = "primary key" if column.primary_key else ""
        rows.append({"column": column.name, "type": column.type.value, "key": key, "access": access})
    _emit(rows, out, as_json=False)


def _table_info(service: str, table: str) -> dict[str, Any]:
    readable = [column.name for column in read_columns(service, table)]
    try:
        writable = [column.name for column in write_columns(service, table)]
    except AllowlistError:
        writable = []
    return {"table": table, "read": readable, "write": writable}


def _emit(body: Any, out: TextIO, *, as_json: bool) -> None:
    rows = _rows_of(body)
    if as_json or rows is None:
        json.dump(body, out, indent=2)
        print(file=out)
        return
    if not rows:
        print("(no rows)", file=out)
        return
    print(_table(rows), file=out)


def _rows_of(body: Any) -> list[Mapping[str, Any]] | None:
    if isinstance(body, list) and all(isinstance(row, dict) for row in body):
        return body
    if isinstance(body, dict) and isinstance(body.get("rows"), list):
        rows = body["rows"]
        if all(isinstance(row, dict) for row in rows):
            return rows
    return None


def _table(rows: Sequence[Mapping[str, Any]]) -> str:
    headers = list(rows[0])
    cells = [[_cell(row.get(header)) for header in headers] for row in rows]
    widths = [len(header) for header in headers]
    for row in cells:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    lines = ["  ".join(header.ljust(widths[index]) for index, header in enumerate(headers))]
    for row in cells:
        lines.append("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))
    return "\n".join(lines)


def _cell(value: Any) -> str:
    if value is None:
        text = ""
    elif isinstance(value, (dict, list)):
        text = json.dumps(value, separators=(",", ":"))
    else:
        text = str(value).replace("\n", " ")
    if len(text) > 60:
        return text[:59] + "…"
    return text


def _error_body(error: urllib.error.HTTPError) -> dict[str, Any]:
    try:
        parsed = json.loads(error.read().decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
        return parsed
    return {"error": {"code": "internal_error", "message": "The request could not be completed.", "issues": []}}


if __name__ == "__main__":
    sys.exit(main())
