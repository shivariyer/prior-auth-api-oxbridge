"""HTTP client for a running Milo.

Health sends no bearer token. SubmitRequest sends the caller's token and,
when one was given, the idempotency key. The token is not part of the
response, and this client does not log it.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

URL_ENV = "MILO_URL"
Opener = Callable[..., Any]


class MiloError(Exception):
    """Milo refused the call or could not be reached.

    ``status`` is the HTTP status, or 0 when Milo did not answer. The text
    of this exception is the error code, not the message or the response body.
    ``issues`` keeps every filing issue from a 422.
    """

    def __init__(self, status: int, code: str, message: str, issues: list[Any] | None = None) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.issues = [] if issues is None else issues
        super().__init__(code)

    def body(self) -> dict[str, Any]:
        """The shared error body, safe to print. It has no bearer token."""
        return {"error": {"code": self.code, "message": self.message, "issues": self.issues}}


class MiloClient:
    """Health, SubmitRequest, and ViewRequest."""

    def __init__(self, base_url: str, opener: Opener = urllib.request.urlopen) -> None:
        self.base_url = base_url.rstrip("/")
        self.opener = opener

    def health(self) -> dict[str, Any]:
        """Process check. No credential is sent."""
        return self._request("GET", "/healthz", None)

    def submit(
        self,
        token: str,
        submission: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """File one authorization request. A blank idempotency key is omitted."""
        headers = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return self._request("POST", "/v1/authorizations", submission, token=token, headers=headers)

    def list_requests(self, token: str, query: list[tuple[str, str]] | None = None) -> dict[str, Any]:
        """List requests in the caller's projection. Only the pairs passed are sent."""
        path = "/v1/authorizations"
        if query:
            path += "?" + urllib.parse.urlencode(query)
        return self._request("GET", path, None, token=token)

    def view_request(self, token: str, request_id: str) -> dict[str, Any]:
        """Read one request. The token is sent once and is not in the response."""
        path = "/v1/authorizations/" + urllib.parse.quote(request_id, safe="")
        return self._request("GET", path, None, token=token)

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        sent = {} if headers is None else dict(headers)
        data = None
        if token is not None:
            sent["Authorization"] = f"Bearer {token}"
        if body is not None:
            data = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=sent)
        try:
            with self.opener(request, timeout=30) as response:
                parsed = json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise _refusal(error) from None
        except urllib.error.URLError:
            raise MiloError(0, "unavailable", "Milo is not reachable.") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise MiloError(0, "unavailable", "Milo returned a response that cannot be read.") from None
        if not isinstance(parsed, dict):
            raise MiloError(0, "unavailable", "Milo returned a response that cannot be read.")
        return parsed


def _refusal(error: urllib.error.HTTPError) -> MiloError:
    parsed = _json_object(error)
    body = parsed.get("error") if isinstance(parsed, dict) else None
    if not isinstance(body, dict):
        return MiloError(error.code, "internal_error", "The request could not be completed.")
    code = body.get("code")
    message = body.get("message")
    issues = body.get("issues")
    if not isinstance(code, str) or not isinstance(message, str) or not isinstance(issues, list):
        return MiloError(error.code, "internal_error", "The request could not be completed.")
    return MiloError(error.code, code, message, issues)


def _json_object(error: urllib.error.HTTPError) -> object:
    try:
        return json.loads(error.read().decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
