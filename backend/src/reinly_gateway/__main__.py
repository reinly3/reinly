"""``python -m reinly_gateway``: run the gateway with uvicorn (REINLY_GATEWAY_* settings)."""

from __future__ import annotations

import uvicorn

from reinly_gateway.config import get_gateway_settings
from reinly_server.core.tls import uvicorn_tls_options


def main() -> None:
    settings = get_gateway_settings()
    uvicorn.run(
        "reinly_gateway.app:create_gateway_app",
        factory=True,
        host=settings.http_host,
        port=settings.http_port,
        **uvicorn_tls_options(
            settings.tls_cert_file,
            settings.tls_key_file,
            settings.tls_client_ca_file,
            settings.tls_client_auth,
        ),
        log_config=None,
    )


if __name__ == "__main__":
    main()
