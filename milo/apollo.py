"""Client for Apollo's Resolve call.

Milo sends the end-user bearer token and reads who the caller is. The token
is not logged, and this client does not call any other Apollo route.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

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
    """Resolve one end-user session."""

    def __init__(self, base_url: str, opener: Opener = urllib.request.urlopen) -> None:
        self.base_url = base_url.rstrip("/")
        self.opener = opener

    def resolve(self, token: str) -> dict[str, Any]:
        """Who this bearer token is. The token is sent once and is not in the result."""
        headers = {"Authorization": f"Bearer {token}"}
        request = urllib.request.Request(
            self.base_url + "/v1/sessions/current",
            method="GET",
            headers=headers,
        )
        try:
            with self.opener(request, timeout=30) as response:
                parsed = json.load(response)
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
