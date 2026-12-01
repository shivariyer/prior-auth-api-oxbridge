"""Run Apollo. Requires GAIA_URL and GAIA_APOLLO_TOKEN."""

from __future__ import annotations

import logging

from apollo.http import App, serve, settings_from_environ


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = settings_from_environ()
    serve(App(settings.gaia), settings.host, settings.port)


if __name__ == "__main__":
    main()
