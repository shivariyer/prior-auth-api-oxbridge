"""Run Milo. Requires GAIA_URL, GAIA_MILO_TOKEN, and APOLLO_URL."""

from __future__ import annotations

import logging

from milo.http import App, serve, settings_from_environ


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = settings_from_environ()
    serve(App(settings.gaia, settings.apollo), settings.host, settings.port)


if __name__ == "__main__":
    main()
