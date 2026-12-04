"""Command line for a running Milo.

    docker compose up --build
    python -m milo.cli health
    python -m milo.cli submit "$PATIENT_ID" \\
        --diagnosis M54.5 \\
        --date-of-service 2026-12-01 \\
        --procedure 99213 cpt 1 \\
        --procedure 72148 cpt 1 \\
        --requester-notes "Low back pain, conservative care completed." \\
        --idempotency-key 8f1c2d3e-4a5b-4678-9c0d-1e2f3a4b5c6d \\
        --token "$MILO_SESSION"
    python -m milo.cli list --approval-status pending --token "$MILO_SESSION"
    python -m milo.cli view "$REQUEST_ID" --token "$MILO_SESSION"

The bearer token is an Apollo session. Milo listens on port 8082.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Sequence
from typing import Any, TextIO

from milo.client import URL_ENV, MiloClient, MiloError, Opener

_DEFAULT_URL = "http://127.0.0.1:8082"
_SESSION_ENV = "MILO_SESSION"


class UsageError(Exception):
    """The command line itself is wrong."""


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
    except MiloError as exc:
        json.dump(exc.body(), err)
        print(file=err)
        return 1
    return 0


def _run(args: argparse.Namespace, opener: Opener, out: TextIO) -> None:
    client = MiloClient(args.url, opener)
    if args.command == "health":
        _emit(client.health(), out)
        return
    if args.command == "submit":
        _emit(
            client.submit(
                _session_token(args),
                _submission(args),
                idempotency_key=args.idempotency_key,
            ),
            out,
        )
        return
    if args.command == "list":
        found = client.list_requests(_session_token(args), _list_query(args))
        rows = found.get("requests")
        if not isinstance(rows, list):
            raise MiloError(0, "unavailable", "Milo returned a response that cannot be read.")
        _emit(rows, out)
        return
    if args.command == "view":
        _emit(client.view_request(_session_token(args), args.request_id), out)
        return
    raise UsageError(f"unknown command {args.command}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m milo.cli",
        description="Call a running Milo.",
        epilog="Start the local stack with docker compose up --build. Milo listens on port 8082.",
    )
    parser.add_argument("--url", default=os.environ.get(URL_ENV) or _DEFAULT_URL)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health", help="Check that the Milo process is up.")
    submit = commands.add_parser("submit", help="File one authorization request.")
    submit.add_argument("patient_id", help="The member's account id.")
    submit.add_argument("--diagnosis", required=True, help="An ICD-10 code, for example M54.5.")
    submit.add_argument("--date-of-service", required=True, help="YYYY-MM-DD.")
    submit.add_argument(
        "--procedure",
        nargs=3,
        action="append",
        required=True,
        metavar=("CODE", "CODE_SYSTEM", "UNITS"),
        help="One procedure: code, cpt or hcpcs, and units. Repeat for each line.",
    )
    submit.add_argument("--requester-notes", help="Clinical note from the office. Omit it to send none.")
    submit.add_argument("--idempotency-key", help="Optional. Scoped to this caller.")
    submit.add_argument("--token", help="Defaults to MILO_SESSION.")
    listed = commands.add_parser("list", help="List authorization requests.")
    listed.add_argument("--approval-status")
    listed.add_argument("--patient-id")
    listed.add_argument("--practice-name")
    listed.add_argument("--queue", help="unassigned.")
    listed.add_argument("--assigned-to", help="me.")
    listed.add_argument("--limit")
    listed.add_argument("--offset")
    listed.add_argument("--token", help="Defaults to MILO_SESSION.")
    view = commands.add_parser("view", help="Read one authorization request.")
    view.add_argument("request_id")
    view.add_argument("--token", help="Defaults to MILO_SESSION.")
    return parser


def _submission(args: argparse.Namespace) -> dict[str, Any]:
    body: dict[str, Any] = {
        "patient_id": args.patient_id,
        "diagnosis": args.diagnosis,
        "date_of_service": args.date_of_service,
        "procedures": [_procedure(code, code_system, units) for code, code_system, units in args.procedure],
    }
    if args.requester_notes is not None:
        body["requester_notes"] = args.requester_notes
    return body


def _procedure(code: str, code_system: str, units: str) -> dict[str, Any]:
    if not units.isdigit():
        raise UsageError("Units must be a whole number.")
    return {"code": code, "code_system": code_system, "units": int(units)}


def _list_query(args: argparse.Namespace) -> list[tuple[str, str]]:
    """Query pairs for the flags that were actually passed."""
    pairs = [
        ("approval_status", args.approval_status),
        ("patient_id", args.patient_id),
        ("practice_name", args.practice_name),
        ("queue", args.queue),
        ("assigned_to", args.assigned_to),
        ("limit", args.limit),
        ("offset", args.offset),
    ]
    return [(name, value) for name, value in pairs if value is not None]


def _session_token(args: argparse.Namespace) -> str:
    token = args.token or os.environ.get(_SESSION_ENV)
    if not token:
        raise UsageError(f"missing {_SESSION_ENV}")
    return token


def _emit(body: Any, out: TextIO) -> None:
    json.dump(body, out, indent=2)
    print(file=out)


if __name__ == "__main__":
    sys.exit(main())
