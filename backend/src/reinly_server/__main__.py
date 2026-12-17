"""``python -m reinly_server``: run the API with uvicorn using REINLY_HTTP_* settings."""

from __future__ import annotations

import uvicorn

from reinly_server.core.config import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "reinly_server.main:create_app",
        factory=True,
        host=settings.http_host,
        port=settings.http_port,
        log_config=None,  # our JSON logging is configured by create_app
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
