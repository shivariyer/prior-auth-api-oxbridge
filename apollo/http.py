"""HTTP entrypoint for Apollo.

``GET /healthz`` only checks that the process is up. It does not call Gaia.
``POST /v1/accounts`` creates an account. ``PATCH /v1/accounts/{user_id}``
changes its name or email. ``PUT /v1/accounts/{user_id}/coverage`` records one plan.
``PATCH`` and ``DELETE /v1/accounts/{user_id}/coverage/{coverage_id}``
change or remove that plan.
``DELETE /v1/accounts/{user_id}`` removes the account.
``POST /v1/accounts/{user_id}/disable`` and ``enable`` change
whether that account can log in. ``POST /v1/sessions`` logs in.
``GET /v1/sessions/current`` resolves the end-user bearer token, and
``DELETE`` revokes it. ``GET /v1/users/{user_id}/permissions`` reads one
account. ``PUT`` on that path sets its type and the links that type requires.
Logs record the method, path, status, and error code. They do not
record emails, tokens, or request bodies.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from gaia.allowlist import APOLLO
from gaia.client import GaiaClient, client_from_environ

from apollo.accounts import (
    create_account,
    delete_account,
    delete_coverage,
    disable_account,
    enable_account,
    failure,
    set_coverage,
    update_account,
    update_coverage,
)
from apollo.sessions import get_permissions, login, logout, new_token, resolve_session, set_permissions, utcnow

logger = logging.getLogger("apollo.http")

HOST_ENV = "APOLLO_HOST"
PORT_ENV = "APOLLO_PORT"
_MAX_BODY = 1_048_576
_PATHS = {"/healthz", "/v1/accounts", "/v1/sessions", "/v1/sessions/current"}
_USER_PERMISSIONS = re.compile(
    r"^/v1/users/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/permissions$"
)
_ACCOUNT_STATE = re.compile(
    r"^/v1/accounts/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/(disable|enable)$"
)
_ACCOUNT_COVERAGE_ID = re.compile(
    r"^/v1/accounts/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"/coverage/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
_ACCOUNT_COVERAGE = re.compile(
    r"^/v1/accounts/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/coverage$"
)
_ACCOUNT = re.compile(
    r"^/v1/accounts/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)
_PHRASES = {
    200: "OK",
    201: "Created",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    500: "Internal Server Error",
}


@dataclass(frozen=True)
class Settings:
    """Process configuration. The Gaia token is held by ``gaia`` and is not logged."""

    gaia: GaiaClient
    host: str
    port: int


def settings_from_environ(
    environ: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> Settings:
    """Read the Gaia address, the Apollo token, and the listen address."""
    env = os.environ if environ is None else environ
    host = env.get(HOST_ENV, "0.0.0.0")
    if host == "":
        raise ValueError(f"missing {HOST_ENV}")
    client = client_from_environ(APOLLO, env) if opener is None else client_from_environ(APOLLO, env, opener)
    return Settings(gaia=client, host=host, port=_port(env.get(PORT_ENV, "8081")))


class App:
    """WSGI application. Accounts and sessions go to Gaia and nowhere else."""

    def __init__(
        self,
        gaia: GaiaClient,
        *,
        clock: Callable[[], datetime] | None = None,
        tokens: Callable[[], str] | None = None,
    ) -> None:
        self.gaia = gaia
        self.clock = utcnow if clock is None else clock
        self.tokens = new_token if tokens is None else tokens

    def __call__(self, environ: Mapping[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        try:
            status, body = self.handle(environ)
        except Exception:
            status, body = failure(500, "internal_error", "The request could not be completed.")
        if body is None:
            payload = b""
            headers = [("Content-Length", "0")]
        else:
            payload = json.dumps(body).encode("utf-8")
            headers = [("Content-Type", "application/json"), ("Content-Length", str(len(payload)))]
        self._log(environ, status, body)
        phrase = _PHRASES.get(status, "Error")
        start_response(f"{status} {phrase}", headers)
        return [payload]

    def handle(self, environ: Mapping[str, Any]) -> tuple[int, dict[str, Any] | None]:
        method = environ.get("REQUEST_METHOD", "")
        path = environ.get("PATH_INFO", "")
        if method == "GET" and path == "/healthz":
            return 200, {"ok": True}
        if method == "POST" and path == "/v1/accounts":
            try:
                body = _json_body(environ)
            except _BadRequest as exc:
                return failure(400, "invalid_email", str(exc))
            return create_account(
                self.gaia,
                body,
                _header(environ, "AUTHORIZATION"),
                now=self.clock(),
            )
        account_state = _ACCOUNT_STATE.fullmatch(path)
        if account_state is not None:
            if method != "POST":
                return failure(405, "method_not_allowed", "The method is not allowed for this route.")
            user_id = account_state.group(1).lower()
            if account_state.group(2) == "disable":
                return disable_account(self.gaia, _header(environ, "AUTHORIZATION"), user_id, now=self.clock())
            return enable_account(self.gaia, _header(environ, "AUTHORIZATION"), user_id, now=self.clock())
        coverage_row = _ACCOUNT_COVERAGE_ID.fullmatch(path)
        if coverage_row is not None:
            user_id = coverage_row.group(1).lower()
            coverage_id = coverage_row.group(2).lower()
            if method == "PATCH":
                try:
                    body = _json_body(environ)
                except _BadRequest as exc:
                    return failure(400, "invalid_coverage", str(exc))
                return update_coverage(
                    self.gaia,
                    _header(environ, "AUTHORIZATION"),
                    user_id,
                    coverage_id,
                    body,
                    now=self.clock(),
                )
            if method == "DELETE":
                return delete_coverage(
                    self.gaia,
                    _header(environ, "AUTHORIZATION"),
                    user_id,
                    coverage_id,
                    now=self.clock(),
                )
            return failure(405, "method_not_allowed", "The method is not allowed for this route.")
        coverage = _ACCOUNT_COVERAGE.fullmatch(path)
        if coverage is not None:
            user_id = coverage.group(1).lower()
            if method == "PUT":
                try:
                    body = _json_body(environ)
                except _BadRequest as exc:
                    return failure(400, "invalid_coverage", str(exc))
                return set_coverage(
                    self.gaia,
                    _header(environ, "AUTHORIZATION"),
                    user_id,
                    body,
                    now=self.clock(),
                )
            return failure(405, "method_not_allowed", "The method is not allowed for this route.")
        account = _ACCOUNT.fullmatch(path)
        if account is not None:
            user_id = account.group(1).lower()
            if method == "PATCH":
                try:
                    body = _json_body(environ)
                except _BadRequest as exc:
                    return failure(400, "invalid_account", str(exc))
                return update_account(
                    self.gaia,
                    _header(environ, "AUTHORIZATION"),
                    user_id,
                    body,
                    now=self.clock(),
                )
            if method == "DELETE":
                return delete_account(self.gaia, _header(environ, "AUTHORIZATION"), user_id, now=self.clock())
            return failure(405, "method_not_allowed", "The method is not allowed for this route.")
        if method == "POST" and path == "/v1/sessions":
            try:
                body = _json_body(environ)
            except _BadRequest as exc:
                return failure(400, "invalid_email", str(exc))
            return login(self.gaia, body, now=self.clock(), token=self.tokens())
        if method == "GET" and path == "/v1/sessions/current":
            return resolve_session(self.gaia, _header(environ, "AUTHORIZATION"), now=self.clock())
        if method == "DELETE" and path == "/v1/sessions/current":
            return logout(self.gaia, _header(environ, "AUTHORIZATION"), now=self.clock())
        user_id = _USER_PERMISSIONS.fullmatch(path)
        if user_id is not None:
            account_id = user_id.group(1).lower()
            if method == "GET":
                return get_permissions(
                    self.gaia,
                    _header(environ, "AUTHORIZATION"),
                    account_id,
                    now=self.clock(),
                )
            if method == "PUT":
                try:
                    body = _json_body(environ)
                except _BadRequest as exc:
                    return failure(400, "invalid_permissions", str(exc))
                return set_permissions(
                    self.gaia,
                    _header(environ, "AUTHORIZATION"),
                    account_id,
                    body,
                    now=self.clock(),
                )
            return failure(405, "method_not_allowed", "The method is not allowed for this route.")
        if path in _PATHS:
            return failure(405, "method_not_allowed", "The method is not allowed for this route.")
        return failure(404, "not_found", "The route does not exist.")

    def _log(self, environ: Mapping[str, Any], status: int, body: dict[str, Any] | None) -> None:
        error = None if body is None else body.get("error")
        code = ""
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            code = " " + error["code"]
        logger.info("%s %s %s%s", environ.get("REQUEST_METHOD", ""), environ.get("PATH_INFO", ""), status, code)


class _BadRequest(Exception):
    """The account request itself is unreadable. The text is a fixed sentence."""


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def bind(app: App, host: str, port: int) -> ThreadingWSGIServer:
    """Listen without serving. ``port`` 0 asks the operating system for a free port."""
    return make_server(host, port, app, server_class=ThreadingWSGIServer, handler_class=_QuietHandler)


def serve(app: App, host: str, port: int) -> None:
    """Serve until the process is stopped. The listen line has no secrets."""
    logger.info("listening on %s:%s", host, port)
    server = bind(app, host, port)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def _header(environ: Mapping[str, Any], name: str) -> str | None:
    value = environ.get(f"HTTP_{name}")
    if value is None or value == "":
        return None
    return value


def _json_body(environ: Mapping[str, Any]) -> object:
    raw = _read_body(environ)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _BadRequest("The request body is not valid JSON.") from None


def _read_body(environ: Mapping[str, Any]) -> bytes:
    raw_length = environ.get("CONTENT_LENGTH") or "0"
    try:
        length = int(raw_length)
    except ValueError:
        raise _BadRequest("The request body is too large.") from None
    if length < 0 or length > _MAX_BODY:
        raise _BadRequest("The request body is too large.")
    return environ["wsgi.input"].read(length)


def _port(raw: str) -> int:
    if not raw.isdigit():
        raise ValueError(f"{PORT_ENV} must be from 1 through 65535")
    port = int(raw)
    if port < 1 or port > 65535:
        raise ValueError(f"{PORT_ENV} must be from 1 through 65535")
    return port
