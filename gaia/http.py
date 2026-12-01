"""HTTP entrypoint for Gaia.

``GET /healthz`` only checks that the process is up. The storage routes
check the service credential, then run one transaction. Logs record the
method, path, status, and error code. They do not record tokens, request
bodies, or database messages.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from gaia.auth import ServiceCredentials, authenticate
from gaia.errors import error_response
from gaia.sql import QueryError
from gaia.tx import execute

logger = logging.getLogger("gaia.http")

DATABASE_URL_ENV = "GAIA_DATABASE_URL"
HOST_ENV = "GAIA_HOST"
PORT_ENV = "GAIA_PORT"
_MAX_BODY = 1_048_576

_ROUTES = {
    ("POST", "/v1/rows/select"): "select",
    ("POST", "/v1/rows/insert"): "insert",
    ("POST", "/v1/rows/update"): "update",
    ("POST", "/v1/rows/delete"): "delete",
    ("POST", "/v1/transactions"): "transaction",
}
_PATHS = {"/healthz", "/v1/rows/select", "/v1/rows/insert", "/v1/rows/update", "/v1/rows/delete", "/v1/transactions"}
_PHRASES = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    500: "Internal Server Error",
}


@dataclass(frozen=True)
class Settings:
    """Process configuration. The database URL is not written to logs."""

    credentials: ServiceCredentials
    database_url: str
    host: str
    port: int


def settings_from_environ(environ: Mapping[str, str] | None = None) -> Settings:
    """Read the database URL, the listen address, and the two service tokens."""
    env = os.environ if environ is None else environ
    url = env.get(DATABASE_URL_ENV, "")
    if url == "":
        raise ValueError(f"missing {DATABASE_URL_ENV}")
    host = env.get(HOST_ENV, "0.0.0.0")
    if host == "":
        raise ValueError(f"missing {HOST_ENV}")
    return Settings(
        credentials=ServiceCredentials.from_environ(env),
        database_url=url,
        host=host,
        port=_port(env.get(PORT_ENV, "8080")),
    )


class App:
    """WSGI application. ``connect`` opens one database connection per call."""

    def __init__(self, credentials: ServiceCredentials, connect: Callable[[], Any]) -> None:
        self.credentials = credentials
        self.connect = connect

    def __call__(self, environ: Mapping[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        try:
            status, body = self.handle(environ)
        except Exception as exc:
            mapped = error_response(exc)
            status, body = mapped.status, mapped.body
        payload = json.dumps(body).encode("utf-8")
        self._log(environ, status, body)
        phrase = _PHRASES.get(status, "Error")
        start_response(
            f"{status} {phrase}",
            [
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(payload))),
            ],
        )
        return [payload]

    def handle(self, environ: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        method = environ.get("REQUEST_METHOD", "")
        path = environ.get("PATH_INFO", "")
        if method == "GET" and path == "/healthz":
            return 200, {"ok": True}
        kind = _ROUTES.get((method, path))
        if kind is None:
            if path in _PATHS:
                return 405, _failure("method_not_allowed", "The method is not allowed for this route.")
            return 404, _failure("not_found", "The route does not exist.")
        caller = authenticate(
            self.credentials,
            authorization=_header(environ, "AUTHORIZATION"),
            actor_service=_header(environ, "X_ACTOR_SERVICE"),
        )
        body = json.loads(_read_body(environ).decode("utf-8"))
        operations = _operations(kind, body)
        with self.connect() as connection:
            results = execute(connection, caller, operations)
        if kind == "transaction":
            return 200, {"results": results}
        return 200, results[0]

    def _log(self, environ: Mapping[str, Any], status: int, body: dict[str, Any]) -> None:
        error = body.get("error")
        code = ""
        if isinstance(error, dict) and isinstance(error.get("code"), str):
            code = " " + error["code"]
        logger.info("%s %s %s%s", environ.get("REQUEST_METHOD", ""), environ.get("PATH_INFO", ""), status, code)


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


def _operations(kind: str, body: object) -> object:
    if not isinstance(body, dict):
        raise QueryError("The request body must be an object.")
    if kind == "transaction":
        unexpected = set(body) - {"operations"}
        if unexpected:
            raise QueryError(f"unexpected field {sorted(unexpected)[0]}")
        if "operations" not in body:
            raise QueryError("operations is required")
        return body["operations"]
    if "op" in body:
        raise QueryError("unexpected field op")
    return [{**body, "op": kind}]


def _read_body(environ: Mapping[str, Any]) -> bytes:
    raw_length = environ.get("CONTENT_LENGTH") or "0"
    try:
        length = int(raw_length)
    except ValueError:
        raise QueryError("The request body is too large.") from None
    if length < 0 or length > _MAX_BODY:
        raise QueryError("The request body is too large.")
    return environ["wsgi.input"].read(length)


def _header(environ: Mapping[str, Any], name: str) -> str | None:
    value = environ.get(f"HTTP_{name}")
    if value is None or value == "":
        return None
    return value


def _port(raw: str) -> int:
    if not raw.isdigit():
        raise ValueError(f"{PORT_ENV} must be from 1 through 65535")
    port = int(raw)
    if port < 1 or port > 65535:
        raise ValueError(f"{PORT_ENV} must be from 1 through 65535")
    return port


def _failure(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "issues": []}}
