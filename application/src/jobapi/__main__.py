"""Entry point: python -m jobapi"""

import uvicorn

from jobapi.app import create_app
from jobapi.config import Settings
from jobapi.logging_setup import configure_logging


def main() -> None:
    settings = Settings.from_env()
    configure_logging(settings.log_level)
    app = create_app(settings)
    # On SIGTERM, requests in flight finish. Then the lifespan hook stops the watcher.
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=8080,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=20,
    )


if __name__ == "__main__":
    main()
