"""HTTP client for Gaia.

Apollo and Milo use this. The service name selects the credential and the
database role. The client does not decide which tables that role may use,
and it does not send an end-user session.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from gaia.allowlist import APOLLO, MILO
from gaia.auth import APOLLO_TOKEN_ENV, MILO_TOKEN_ENV

URL_ENV = "GAIA_URL"
_TOKEN_ENV = {APOLLO: APOLLO_TOKEN_ENV, MILO: MILO_TOKEN_ENV}
Opener = Callable[..., Any]


class GaiaError(Exception):
    """Gaia refused the call or could not be reached.

    ``status`` is the HTTP status, or 0 when Gaia did not answer.
    ``constraint`` is set for a constraint failure. The text of this
    exception is the error code, not the message or the response body.
    """

    def __init__(self, status: int, code: str, message: str, constraint: str | None = None) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.constraint = constraint
        super().__init__(code)

    def body(self) -> dict[str, Any]:
        """The shared error body, safe to print. It has no row contents."""
        error: dict[str, Any] = {"code": self.code, "message": self.message, "issues": []}
        if self.constraint is not None:
            error["constraint"] = self.constraint
        return {"error": error}


class GaiaClient:
    """Select, insert, update, delete, and one transaction, as one service."""

    def __init__(self, base_url: str, service: str, token: str, opener: Opener = urllib.request.urlopen) -> None:
        if service not in _TOKEN_ENV:
            raise ValueError(f"unknown service {service}")
        self.base_url = base_url.rstrip("/")
        self.service = service
        self.token = token
        self.opener = opener

    def health(self) -> dict[str, Any]:
        """Process check. No service credential is sent."""
        return self._request("GET", "/healthz", None)

    def select(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post("/v1/rows/select", body)

    def insert(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post("/v1/rows/insert", body)

    def update(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post("/v1/rows/update", body)

    def delete(self, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._post("/v1/rows/delete", body)

    def transaction(self, operations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        return self._post("/v1/transactions", {"operations": list(operations)})

    def _post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._request("POST", path, body)

    def _request(self, method: str, path: str, body: Mapping[str, Any] | None) -> dict[str, Any]:
        headers = {}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers = {
                "Authorization": f"Bearer {self.token}",
                "X-Actor-Service": self.service,
                "Content-Type": "application/json",
            }
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self.opener(request, timeout=30) as response:
                parsed = json.load(response)
        except urllib.error.HTTPError as error:
            raise _refusal(error) from None
        except urllib.error.URLError:
            raise GaiaError(0, "unavailable", "Gaia is not reachable.") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GaiaError(0, "unavailable", "Gaia returned a response that cannot be read.") from None
        if not isinstance(parsed, dict):
            raise GaiaError(0, "unavailable", "Gaia returned a response that cannot be read.")
        return parsed


def client_from_environ(
    service: str,
    environ: Mapping[str, str] | None = None,
    opener: Opener = urllib.request.urlopen,
) -> GaiaClient:
    """Read ``GAIA_URL`` and the token for ``service``. A missing value is named, not echoed."""
    if service not in _TOKEN_ENV:
        raise ValueError(f"unknown service {service}")
    env = os.environ if environ is None else environ
    url = env.get(URL_ENV, "")
    token_env = _TOKEN_ENV[service]
    token = env.get(token_env, "")
    if url == "":
        raise ValueError(f"missing {URL_ENV}")
    if token == "":
        raise ValueError(f"missing {token_env}")
    return GaiaClient(url, service, token, opener)


def _refusal(error: urllib.error.HTTPError) -> GaiaError:
    parsed = _json_object(error)
    body = parsed.get("error") if isinstance(parsed, dict) else None
    if not isinstance(body, dict):
        return GaiaError(error.code, "internal_error", "The request could not be completed.")
    code = body.get("code")
    message = body.get("message")
    if not isinstance(code, str) or not isinstance(message, str):
        return GaiaError(error.code, "internal_error", "The request could not be completed.")
    constraint = body.get("constraint")
    return GaiaError(error.code, code, message, constraint if isinstance(constraint, str) else None)


def _json_object(error: urllib.error.HTTPError) -> object:
    try:
        return json.loads(error.read().decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
