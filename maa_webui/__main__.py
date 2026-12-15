"""`python -m maa_webui`: serve the app with uvicorn on MAA_WEBUI_HOST:MAA_WEBUI_PORT."""

from __future__ import annotations

import logging

import uvicorn

from .app import create_app
from .settings import Settings


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    settings = Settings.from_env()
    app = create_app(settings)
    # Open log streams would otherwise hold up shutdown; the running maa child is stopped in the lifespan afterwards.
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info", proxy_headers=False, server_header=False, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
