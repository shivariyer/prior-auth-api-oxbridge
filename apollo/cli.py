"""Command line for a running Apollo.

    docker compose up --build
    python -m apollo.cli health
    python -m apollo.cli create-account "Ada Lovelace" ada@example.com
    python -m apollo.cli login ada@example.com
    python -m apollo.cli session --token "$APOLLO_SESSION"
    python -m apollo.cli logout --token "$APOLLO_SESSION"
    python -m apollo.cli permissions "$USER_ID" --token "$APOLLO_SESSION"
    python -m apollo.cli set-permissions "$USER_ID" --user-type reviewer --token "$APOLLO_SESSION"
    python -m apollo.cli delete-account "$USER_ID" --token "$APOLLO_SESSION"
    python -m apollo.cli disable "$USER_ID" --token "$APOLLO_SESSION"
    python -m apollo.cli enable "$USER_ID" --token "$APOLLO_SESSION"
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from collections.abc import Sequence
from typing import Any, TextIO

from apollo.client import URL_ENV, ApolloClient, ApolloError, Opener

_DEFAULT_URL = "http://127.0.0.1:8081"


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
    except ApolloError as exc:
        json.dump(exc.body(), err)
        print(file=err)
        return 1
    return 0


def _run(args: argparse.Namespace, opener: Opener, out: TextIO) -> None:
    client = ApolloClient(args.url, opener)
    if args.command == "health":
        _emit(client.health(), out)
        return
    if args.command == "create-account":
        _emit(
            client.create_account(
                args.name,
                args.email,
                args.token,
                user_type=args.user_type,
                practice_name=args.practice_name,
                timezone=args.timezone,
            ),
            out,
        )
        return
    if args.command == "update-account":
        _emit(
            client.update_account(_session_token(args), args.user_id, name=args.name, email=args.email),
            out,
        )
        return
    if args.command == "set-coverage":
        coverage: dict[str, object] = {
            "health_plan_name": args.health_plan_name,
            "health_plan_id": args.health_plan_id,
            "coverage_start": args.coverage_start,
            "coverage_end": args.coverage_end,
        }
        if args.coverage_rules is not None:
            coverage["coverage_rules"] = args.coverage_rules
        if args.is_primary is not None:
            coverage["is_primary"] = args.is_primary == "true"
        _emit(client.set_coverage(_session_token(args), args.user_id, coverage), out)
        return
    if args.command == "update-coverage":
        changes: dict[str, object] = {}
        if args.health_plan_name is not None:
            changes["health_plan_name"] = args.health_plan_name
        if args.health_plan_id is not None:
            changes["health_plan_id"] = args.health_plan_id
        if args.coverage_start is not None:
            changes["coverage_start"] = args.coverage_start
        if args.coverage_end is not None:
            changes["coverage_end"] = args.coverage_end
        if args.coverage_rules is not None:
            changes["coverage_rules"] = None if args.coverage_rules == "" else args.coverage_rules
        if args.is_primary is not None:
            changes["is_primary"] = args.is_primary == "true"
        _emit(
            client.update_coverage(_session_token(args), args.user_id, args.coverage_id, changes),
            out,
        )
        return
    if args.command == "delete-coverage":
        client.delete_coverage(_session_token(args), args.user_id, args.coverage_id)
        return
    if args.command == "login":
        _emit(client.login(args.email), out)
        return
    if args.command == "session":
        _emit(client.resolve_session(_session_token(args)), out)
        return
    if args.command == "logout":
        client.logout(_session_token(args))
        return
    if args.command == "permissions":
        _emit(client.get_permissions(_session_token(args), args.user_id), out)
        return
    if args.command == "set-permissions":
        permissions: dict[str, object] = {"user_type": args.user_type}
        if args.user_type == "officer":
            permissions["practice_name"] = args.practice_name
            permissions["timezone"] = args.timezone
            permissions["patient_ids"] = args.patient_id
        elif args.user_type == "reviewer":
            permissions["patient_ids"] = args.patient_id
        _emit(client.set_permissions(_session_token(args), args.user_id, permissions), out)
        return
    if args.command == "delete-account":
        client.delete_account(_session_token(args), args.user_id)
        return
    if args.command == "disable":
        client.disable_account(_session_token(args), args.user_id)
        return
    if args.command == "enable":
        client.enable_account(_session_token(args), args.user_id)
        return
    raise UsageError(f"unknown command {args.command}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m apollo.cli",
        description="Call a running Apollo.",
        epilog="Start the local stack with docker compose up --build. Apollo listens on port 8081.",
    )
    parser.add_argument("--url", default=os.environ.get(URL_ENV) or _DEFAULT_URL)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health", help="Check that the Apollo process is up.")
    create = commands.add_parser("create-account", help="Create a member account.")
    create.add_argument("name")
    create.add_argument("email")
    create.add_argument("--user-type", help="Admin only. Omitted means member.")
    create.add_argument("--practice-name", help="Required when the type is officer.")
    create.add_argument("--timezone", help="IANA timezone. Required when the type is officer.")
    create.add_argument("--token", help="Admin session. Omit it to register without a session.")
    update = commands.add_parser("update-account", help="Change an account name or email.")
    update.add_argument("user_id")
    update.add_argument("--name")
    update.add_argument("--email")
    update.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    coverage = commands.add_parser("set-coverage", help="Record a member's coverage.")
    coverage.add_argument("user_id")
    coverage.add_argument("--health-plan-name", required=True)
    coverage.add_argument("--health-plan-id", required=True)
    coverage.add_argument("--coverage-start", required=True)
    coverage.add_argument("--coverage-end", required=True)
    coverage.add_argument("--coverage-rules")
    coverage.add_argument("--is-primary", choices=("true", "false"))
    coverage.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    change_coverage = commands.add_parser("update-coverage", help="Change fields on one plan.")
    change_coverage.add_argument("user_id")
    change_coverage.add_argument("coverage_id")
    change_coverage.add_argument("--health-plan-name")
    change_coverage.add_argument("--health-plan-id")
    change_coverage.add_argument("--coverage-start")
    change_coverage.add_argument("--coverage-end")
    change_coverage.add_argument("--coverage-rules", help="An empty value clears the rules.")
    change_coverage.add_argument("--is-primary", choices=("true", "false"))
    change_coverage.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    remove_coverage = commands.add_parser("delete-coverage", help="Remove one plan.")
    remove_coverage.add_argument("user_id")
    remove_coverage.add_argument("coverage_id")
    remove_coverage.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    session = commands.add_parser("login", help="Log in with an email address. Prints the token once.")
    session.add_argument("email")
    current = commands.add_parser("session", help="Resolve a bearer token.")
    current.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    sign_out = commands.add_parser("logout", help="Revoke a bearer token.")
    sign_out.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    permissions = commands.add_parser("permissions", help="Read one account.")
    permissions.add_argument("user_id")
    permissions.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    set_type = commands.add_parser("set-permissions", help="Set an account type and its links.")
    set_type.add_argument("user_id")
    set_type.add_argument("--user-type", required=True)
    set_type.add_argument("--practice-name")
    set_type.add_argument("--timezone")
    set_type.add_argument("--patient-id", action="append", default=[])
    set_type.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    delete = commands.add_parser("delete-account", help="Delete an account.")
    delete.add_argument("user_id")
    delete.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    disable = commands.add_parser("disable", help="Disable an account.")
    disable.add_argument("user_id")
    disable.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    enable = commands.add_parser("enable", help="Enable an account.")
    enable.add_argument("user_id")
    enable.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    return parser


def _session_token(args: argparse.Namespace) -> str:
    token = args.token or os.environ.get("APOLLO_SESSION")
    if not token:
        raise UsageError("missing APOLLO_SESSION")
    return token


def _emit(body: dict[str, Any], out: TextIO) -> None:
    json.dump(body, out, indent=2)
    print(file=out)


if __name__ == "__main__":
    sys.exit(main())
