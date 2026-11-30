"""Run Gaia. Requires GAIA_DATABASE_URL, GAIA_APOLLO_TOKEN, and GAIA_MILO_TOKEN."""

from __future__ import annotations

import logging

import psycopg

from gaia.http import App, serve, settings_from_environ


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = settings_from_environ()
    app = App(settings.credentials, lambda: psycopg.connect(settings.database_url))
    serve(app, settings.host, settings.port)


if __name__ == "__main__":
    main()
