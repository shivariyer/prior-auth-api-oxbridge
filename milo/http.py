"""HTTP entrypoint for Milo.

``GET /healthz`` only checks that the process is up. It does not call Apollo
or Gaia. ``POST /v1/authorizations`` files one request. ``GET`` on that path,
and ``GET /v1/authorizations/{id}``, read requests.
Logs record the method, path, status, and error code. They do not
record bearer tokens, patient names, requester notes, or denial reasons.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from gaia.allowlist import MILO
from gaia.client import GaiaClient, client_from_environ

from milo.apollo import ApolloClient
from milo.errors import failure
from milo.submit import submit_request
from milo.view import view_request


logger = logging.getLogger("milo.http")

HOST_ENV = "MILO_HOST"
PORT_ENV = "MILO_PORT"
APOLLO_URL_ENV = "APOLLO_URL"
_MAX_BODY = 1_048_576
_PATHS = {"/healthz", "/v1/authorizations"}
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
    422: "Unprocessable Entity",
    500: "Internal Server Error",
}


@dataclass(frozen=True)
class Settings:
    """Process configuration. The Gaia token is held by ``gaia`` and is not logged."""

    gaia: GaiaClient
    apollo: ApolloClient
    host: str
    port: int


def settings_from_environ(
    environ: Mapping[str, str] | None = None,
    opener: Callable[..., Any] | None = None,
) -> Settings:
    """Read the Gaia address, the Milo token, the Apollo address, and the listen address."""
    env = os.environ if environ is None else environ
    host = env.get(HOST_ENV, "0.0.0.0")
    if host == "":
        raise ValueError(f"missing {HOST_ENV}")
    apollo_url = env.get(APOLLO_URL_ENV, "")
    if apollo_url == "":
        raise ValueError(f"missing {APOLLO_URL_ENV}")
    gaia = client_from_environ(MILO, env) if opener is None else client_from_environ(MILO, env, opener)
    apollo = ApolloClient(apollo_url, urllib.request.urlopen if opener is None else opener)
    return Settings(gaia=gaia, apollo=apollo, host=host, port=_port(env.get(PORT_ENV, "8082")))


class App:
    """WSGI application. Authorization calls go to Apollo and Gaia, never to PostgreSQL."""

    def __init__(
        self,
        gaia: GaiaClient,
        apollo: ApolloClient,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.gaia = gaia
        self.apollo = apollo
        self.clock = _utcnow if clock is None else clock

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
        if path == "/v1/authorizations":
            if method == "GET":
                return view_request(
                    self.gaia,
                    self.apollo,
                    _header(environ, "AUTHORIZATION"),
                    None,
                    environ.get("QUERY_STRING", ""),
                )
            if method != "POST":
                return failure(405, "method_not_allowed", "The method is not allowed for this route.")
            try:
                body = _json_body(environ)
                body_error = None
            except _BadRequest as exc:
                body = None
                body_error = str(exc)
            return submit_request(
                self.gaia,
                self.apollo,
                _header(environ, "AUTHORIZATION"),
                _header(environ, "IDEMPOTENCY_KEY"),
                body,
                body_error=body_error,
                now=self.clock(),
            )
        request_id = _request_id(path)
        if request_id is not None:
            if method != "GET":
                return failure(405, "method_not_allowed", "The method is not allowed for this route.")
            return view_request(
                self.gaia,
                self.apollo,
                _header(environ, "AUTHORIZATION"),
                request_id,
                environ.get("QUERY_STRING", ""),
            )
        if path in _PATHS:
            return failure(405, "method_not_allowed", "The method is not allowed for this route.")
        return failure(404, "not_found", "The route does not exist.")

    def _log(self, environ: Mapping[str, Any], status: int, body: dict[str, Any] | None) -> None:
        error = None if body is None else body.get("error")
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


def _request_id(path: str) -> str | None:
    """The id in ``/v1/authorizations/{id}``. A trailing slash or extra segment is not an id."""
    prefix = "/v1/authorizations/"
    if not path.startswith(prefix):
        return None
    request_id = path[len(prefix):]
    if request_id == "" or "/" in request_id:
        return None
    return request_id


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _header(environ: Mapping[str, Any], name: str) -> str | None:
    value = environ.get(f"HTTP_{name}")
    if value is None or value == "":
        return None
    return value


class _BadRequest(Exception):
    """The submission itself is unreadable. The text is a fixed sentence."""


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
