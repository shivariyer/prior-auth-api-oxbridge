"""A service token is accepted only with the matching X-Actor-Service."""

import unittest

from gaia.auth import (
    APOLLO_TOKEN_ENV,
    MILO_TOKEN_ENV,
    AuthenticationError,
    ServiceCredentials,
    authenticate,
)

APOLLO_TOKEN = "apollo-service-token"
MILO_TOKEN = "milo-service-token"


def credentials() -> ServiceCredentials:
    return ServiceCredentials(apollo=APOLLO_TOKEN, milo=MILO_TOKEN)


def accept(authorization: str | None, actor: str | None):
    return authenticate(credentials(), authorization=authorization, actor_service=actor)


class AuthenticateTest(unittest.TestCase):
    def test_apollo_token_selects_the_apollo_role(self) -> None:
        caller = accept(f"Bearer {APOLLO_TOKEN}", "apollo")
        self.assertEqual(caller.service, "apollo")
        self.assertEqual(caller.role, "apollo_svc")

    def test_milo_token_selects_the_milo_role(self) -> None:
        caller = accept(f"Bearer {MILO_TOKEN}", "milo")
        self.assertEqual(caller.service, "milo")
        self.assertEqual(caller.role, "milo_svc")

    def test_bearer_scheme_is_case_insensitive(self) -> None:
        caller = accept(f"bearer {MILO_TOKEN}", "milo")
        self.assertEqual(caller.role, "milo_svc")

    def test_token_for_the_other_service_is_rejected(self) -> None:
        with self.assertRaises(AuthenticationError) as raised:
            accept(f"Bearer {MILO_TOKEN}", "apollo")
        self.assertNotIn(MILO_TOKEN, str(raised.exception))
        with self.assertRaises(AuthenticationError):
            accept(f"Bearer {APOLLO_TOKEN}", "milo")

    def test_missing_or_malformed_credential_is_rejected(self) -> None:
        rejects = [
            (None, "apollo"),
            (f"Bearer {APOLLO_TOKEN}", None),
            (f"Bearer {APOLLO_TOKEN}", "propylon"),
            ("Bearer wrong-token", "apollo"),
            ("Bearer", "apollo"),
            (f"Basic {APOLLO_TOKEN}", "apollo"),
            (f"Bearer {APOLLO_TOKEN} extra", "apollo"),
            ("", "milo"),
        ]
        for authorization, actor in rejects:
            with self.subTest(authorization=authorization, actor=actor):
                with self.assertRaises(AuthenticationError):
                    accept(authorization, actor)

    def test_tokens_must_be_present_and_different(self) -> None:
        with self.assertRaises(ValueError):
            ServiceCredentials(apollo="", milo=MILO_TOKEN)
        with self.assertRaises(ValueError):
            ServiceCredentials(apollo=APOLLO_TOKEN, milo=APOLLO_TOKEN)

    def test_tokens_are_read_from_the_environment(self) -> None:
        loaded = ServiceCredentials.from_environ(
            {APOLLO_TOKEN_ENV: APOLLO_TOKEN, MILO_TOKEN_ENV: MILO_TOKEN}
        )
        self.assertEqual(loaded.apollo, APOLLO_TOKEN)
        self.assertEqual(loaded.milo, MILO_TOKEN)
        with self.assertRaises(ValueError) as raised:
            ServiceCredentials.from_environ({APOLLO_TOKEN_ENV: APOLLO_TOKEN})
        self.assertIn(MILO_TOKEN_ENV, str(raised.exception))
        self.assertNotIn(APOLLO_TOKEN, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
