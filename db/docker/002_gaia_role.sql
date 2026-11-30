-- Login role for the Gaia process. It has no table grants of its own.
-- Each request runs SET LOCAL ROLE to apollo_svc or milo_svc.
-- The local database trusts connections on the compose network, so this
-- role has no password. The chart creates the password user at deploy time.

CREATE ROLE gaia LOGIN NOINHERIT;
GRANT apollo_svc TO gaia;
GRANT milo_svc TO gaia;
