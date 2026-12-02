"""Command line for a running Apollo.

    docker compose up --build
    python -m apollo.cli health
    python -m apollo.cli create-account ada@example.com
    python -m apollo.cli login ada@example.com
    python -m apollo.cli session --token "$APOLLO_SESSION"
    python -m apollo.cli logout --token "$APOLLO_SESSION"
    python -m apollo.cli permissions "$USER_ID" --token "$APOLLO_SESSION"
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
        _emit(client.create_account(args.email), out)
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
    create = commands.add_parser("create-account", help="Create an account from an email address.")
    create.add_argument("email")
    session = commands.add_parser("login", help="Log in with an email address. Prints the token once.")
    session.add_argument("email")
    current = commands.add_parser("session", help="Resolve a bearer token.")
    current.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    sign_out = commands.add_parser("logout", help="Revoke a bearer token.")
    sign_out.add_argument("--token", help="Defaults to APOLLO_SESSION.")
    permissions = commands.add_parser("permissions", help="Read one account.")
    permissions.add_argument("user_id")
    permissions.add_argument("--token", help="Defaults to APOLLO_SESSION.")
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
