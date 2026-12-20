"""HTTP/API executor (10.2.7): allowed hosts, no internal addresses, injected secrets.

* The host must be a registered ``http`` target of the tenant or in the gateway's
  ``http_allowed_hosts``.
* Every address the host resolves to must be public (unless ``allow_private_hosts`` for
  local testing): no loopback, private, link-local (cloud metadata) or reserved ranges.
* No redirects (a redirect could lead anywhere); timeouts; the response body is capped.
* ``credential_ref`` names a vault entry (``http``). Its value is a bearer token, or JSON
  ``{"header": "...", "value": "..."}``. It is added by the gateway; the agent can't set
  auth headers itself (the action schema forbids them, and they're stripped here again).
  The secret is scrubbed from the response.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import socket
from typing import Any
from urllib.parse import urlsplit

from reinly_gateway.executors.base import ExecutionContext, Outcome, Refused, cut, now

FORBIDDEN_HEADERS = frozenset(
    {"authorization", "cookie", "proxy-authorization", "x-api-key", "host", "content-length",
     "transfer-encoding", "connection"}
)  # fmt: skip


async def resolve_public(host: str, port: int, allow_private: bool) -> list[str]:
    """Addresses for ``host``; refuses if any of them is not public. Raises Refused."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise Refused(f"host {host!r} does not resolve") from error
    addresses = sorted({str(info[4][0]) for info in infos})
    if not addresses:
        raise Refused(f"host {host!r} does not resolve")
    if not allow_private:
        for address in addresses:
            if not ipaddress.ip_address(address.split("%")[0]).is_global:
                raise Refused(f"host {host!r} resolves to a non-public address")
    return addresses


async def registered_hosts(context: ExecutionContext) -> set[str]:
    from sqlalchemy import select

    from reinly_server.policies.models import Target

    names = await context.session.scalars(
        select(Target.name).where(Target.tenant_id == context.tenant_id, Target.kind == "http")
    )
    return {n.lower() for n in names} | {h.lower() for h in context.settings.http_allowed_hosts}


def _body(params: dict[str, Any]) -> bytes | None:
    if "body" not in params or params["body"] is None:
        return None
    encoding = params.get("body_encoding", "json")
    if encoding == "json":
        return json.dumps(params["body"], separators=(",", ":")).encode()
    if encoding == "base64":
        try:
            return base64.b64decode(str(params["body"]), validate=True)
        except ValueError as error:
            raise Refused("body is not valid base64") from error
    return str(params["body"]).encode()


class HttpExecutor:
    types = frozenset({"api_call"})

    async def execute(self, context: ExecutionContext) -> Outcome:
        import httpx

        url = str(context.target.get("url", ""))
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("https", "http") or not host:
            raise Refused("only http(s) URLs with a host are allowed")
        if parts.username or parts.password:
            raise Refused("credentials in the URL are not allowed")
        if host not in await registered_hosts(context):
            raise Refused(f"host {host!r} is not registered for this tenant")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        await resolve_public(host, port, context.settings.allow_private_hosts)

        params = context.parameters
        headers = {
            str(k): str(v)
            for k, v in dict(params.get("headers") or {}).items()
            if str(k).lower() not in FORBIDDEN_HEADERS
        }
        if params.get("body_encoding", "json") == "json" and "body" in params:
            headers.setdefault("Content-Type", "application/json")
        ref = params.get("credential_ref")
        if ref:
            secret = await context.credential("http", str(ref))
            header, value = "Authorization", f"Bearer {secret}"
            if secret.startswith("{"):
                try:
                    spec = json.loads(secret)
                    header, value = str(spec["header"]), str(spec["value"])
                    context.secrets.append(value)
                except (ValueError, KeyError, TypeError) as error:
                    raise Refused("credential has an unexpected format") from error
            headers[header] = value
        timeout = min(int(params.get("timeout_seconds", 30)), context.settings.max_execution_s)
        limit = context.settings.max_http_response_bytes
        started = now()
        try:
            async with (
                httpx.AsyncClient(
                    timeout=timeout, follow_redirects=False, trust_env=False
                ) as client,
                client.stream(
                    str(params.get("method", "GET")), url, headers=headers, content=_body(params)
                ) as response,
            ):
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > limit:
                        break
                text, truncated = cut(bytes(data), limit)
                result = {
                    "status_code": response.status_code,
                    "headers": {
                        k: v for k, v in response.headers.items()
                        if k.lower() not in ("set-cookie", "authorization")
                    },
                    "body": text,
                    "truncated": truncated,
                }  # fmt: skip
                code = response.status_code
        except httpx.TimeoutException:
            return Outcome("timeout", started, now(), {"error": f"timed out after {timeout}s"},
                           error_code="EXECUTION_TIMEOUT")  # fmt: skip
        except httpx.HTTPError as error:
            return Outcome("failed", started, now(), {"error": type(error).__name__},
                           error_code="EXECUTION_FAILED")  # fmt: skip
        ok = code < 400
        return Outcome("succeeded" if ok else "failed", started, now(), result, http_status=code,
                       error_code=None if ok else "EXECUTION_FAILED")  # fmt: skip
