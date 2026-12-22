"""``python -m reinly_server``: run the API with uvicorn using REINLY_HTTP_* settings."""

from __future__ import annotations

import uvicorn

from reinly_server.core.config import get_settings
from reinly_server.core.tls import uvicorn_tls_options


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "reinly_server.main:create_app",
        factory=True,
        host=settings.http_host,
        port=settings.http_port,
        **uvicorn_tls_options(
            settings.tls_cert_file,
            settings.tls_key_file,
            settings.tls_client_ca_file,
            settings.tls_client_auth,
        ),
        log_config=None,  # our JSON logging is configured by create_app
        proxy_headers=True,
    )


if __name__ == "__main__":
    main()
