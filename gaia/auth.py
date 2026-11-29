"""Service credentials.

A caller presents Authorization: Bearer and X-Actor-Service. The token has to
be the one configured for that service. The pair selects the database role
for the transaction. Every failure is the same error, so a response does not
say whether the header or the token was wrong, and the token is never included
in the message.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Mapping
from dataclasses import dataclass

from gaia.allowlist import APOLLO, MILO

_ROLES = {APOLLO: "apollo_svc", MILO: "milo_svc"}

APOLLO_TOKEN_ENV = "GAIA_APOLLO_TOKEN"
MILO_TOKEN_ENV = "GAIA_MILO_TOKEN"


class AuthenticationError(Exception):
    """The service credential is missing or does not match. HTTP 401."""


@dataclass(frozen=True)
class Caller:
    """An authenticated Apollo or Milo call, and the role it runs as."""

    service: str
    role: str


@dataclass(frozen=True)
class ServiceCredentials:
    """The two configured tokens. They must both be set and must differ."""

    apollo: str
    milo: str

    def __post_init__(self) -> None:
        if self.apollo == "" or self.milo == "":
            raise ValueError("service tokens must be non-empty")
        if _same(self.apollo, self.milo):
            raise ValueError("apollo and milo service tokens must differ")

    @classmethod
    def from_environ(cls, environ: Mapping[str, str] | None = None) -> ServiceCredentials:
        env = os.environ if environ is None else environ
        missing = [name for name in (APOLLO_TOKEN_ENV, MILO_TOKEN_ENV) if not env.get(name)]
        if missing:
            raise ValueError(f"missing {', '.join(missing)}")
        return cls(apollo=env[APOLLO_TOKEN_ENV], milo=env[MILO_TOKEN_ENV])

    def _expected(self, service: str) -> str | None:
        if service == APOLLO:
            return self.apollo
        if service == MILO:
            return self.milo
        return None


def authenticate(
    credentials: ServiceCredentials,
    *,
    authorization: str | None,
    actor_service: str | None,
) -> Caller:
    """Accept the bearer token only when it belongs to X-Actor-Service."""
    expected = None if actor_service is None else credentials._expected(actor_service)
    presented = _bearer_token(authorization)
    if expected is None or presented is None or not _same(presented, expected):
        raise AuthenticationError("service credential rejected")
    return Caller(service=actor_service, role=_ROLES[actor_service])


def _bearer_token(authorization: str | None) -> str | None:
    if authorization is None:
        return None
    scheme, separator, token = authorization.partition(" ")
    if separator != " " or scheme.lower() != "bearer" or token == "" or " " in token:
        return None
    return token


def _same(presented: str, expected: str) -> bool:
    # Hash first so the comparison does not stop early on a shorter token.
    return hmac.compare_digest(_digest(presented), _digest(expected))


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()
