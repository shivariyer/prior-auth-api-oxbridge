"""HTTP client for a running Apollo.

CreateAccount and Login send no bearer token. The other calls send the caller's token.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

URL_ENV = "APOLLO_URL"
Opener = Callable[..., Any]


class ApolloError(Exception):
    """Apollo refused the call or could not be reached.

    ``status`` is the HTTP status, or 0 when Apollo did not answer. The text
    of this exception is the error code, not the message or the response body.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        self.message = message
        super().__init__(code)

    def body(self) -> dict[str, Any]:
        """The shared error body, safe to print."""
        return {"error": {"code": self.code, "message": self.message, "issues": []}}


class ApolloClient:
    """Health, accounts, sessions, and GetPermissions."""

    def __init__(self, base_url: str, opener: Opener = urllib.request.urlopen) -> None:
        self.base_url = base_url.rstrip("/")
        self.opener = opener

    def health(self) -> dict[str, Any]:
        """Process check."""
        return self._request("GET", "/healthz", None)

    def create_account(self, email: str) -> dict[str, Any]:
        """Create an account. The server trims and lowercases ``email``."""
        return self._request("POST", "/v1/accounts", {"email": email})

    def login(self, email: str) -> dict[str, Any]:
        """Log in. The plaintext token is in the response and is not sent again."""
        return self._request("POST", "/v1/sessions", {"email": email})

    def resolve_session(self, token: str) -> dict[str, Any]:
        """Resolve a bearer token. The token is sent once and is not in the response."""
        return self._request("GET", "/v1/sessions/current", None, token=token)

    def logout(self, token: str) -> None:
        """Revoke a bearer token. A successful call has an empty body."""
        self._request("DELETE", "/v1/sessions/current", None, token=token, empty=True)

    def delete_account(self, token: str, user_id: str) -> None:
        """Delete an account. A successful call has an empty body."""
        path = "/v1/accounts/" + urllib.parse.quote(user_id, safe="")
        self._request("DELETE", path, None, token=token, empty=True)

    def disable_account(self, token: str, user_id: str) -> None:
        """Disable an account. A successful call has an empty body."""
        path = "/v1/accounts/" + urllib.parse.quote(user_id, safe="") + "/disable"
        self._request("POST", path, None, token=token, empty=True)

    def enable_account(self, token: str, user_id: str) -> None:
        """Enable an account. A successful call has an empty body."""
        path = "/v1/accounts/" + urllib.parse.quote(user_id, safe="") + "/enable"
        self._request("POST", path, None, token=token, empty=True)

    def get_permissions(self, token: str, user_id: str) -> dict[str, Any]:
        """Read one account. The token is sent once and is not in the response."""
        path = "/v1/users/" + urllib.parse.quote(user_id, safe="") + "/permissions"
        return self._request("GET", path, None, token=token)

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        token: str | None = None,
        empty: bool = False,
    ) -> Any:
        headers = {}
        data = None
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with self.opener(request, timeout=30) as response:
                raw = response.read()
                if raw == b"" and empty:
                    return None
                parsed = json.loads(raw)
        except urllib.error.HTTPError as error:
            raise _refusal(error) from None
        except urllib.error.URLError:
            raise ApolloError(0, "unavailable", "Apollo is not reachable.") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ApolloError(0, "unavailable", "Apollo returned a response that cannot be read.") from None
        if not isinstance(parsed, dict):
            raise ApolloError(0, "unavailable", "Apollo returned a response that cannot be read.")
        return parsed


def _refusal(error: urllib.error.HTTPError) -> ApolloError:
    parsed = _json_object(error)
    body = parsed.get("error") if isinstance(parsed, dict) else None
    if not isinstance(body, dict):
        return ApolloError(error.code, "internal_error", "The request could not be completed.")
    code = body.get("code")
    message = body.get("message")
    if not isinstance(code, str) or not isinstance(message, str):
        return ApolloError(error.code, "internal_error", "The request could not be completed.")
    return ApolloError(error.code, code, message)


def _json_object(error: urllib.error.HTTPError) -> object:
    try:
        return json.loads(error.read().decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
