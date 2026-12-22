# TLS everywhere and mutual TLS (task 18.6)

Every link that carries a token, an action or a credential must be encrypted. Outside `local` and `test`, the API and the gateway **refuse to start** until each link either uses TLS or the operator has stated that it doesn't need to. The error message lists every link that is still plaintext.

| Link | Setting | How it is checked |
|---|---|---|
| Agents and dashboard → API | `REINLY_TLS_CERT_FILE` + `REINLY_TLS_KEY_FILE`, or `REINLY_TLS_TERMINATED_BY_PROXY=true` | Start-up refuses neither |
| API → PostgreSQL | `?ssl=require` (or `sslmode=require`/`verify-ca`/`verify-full`) in `REINLY_DATABASE_URL`; a Unix socket also counts | Start-up |
| API → Redis | `rediss://` in `REINLY_REDIS_URL`; `unix://` also counts | Start-up |
| API → gateway | `https://` in `REINLY_GATEWAY_URL`; optional private CA and mTLS (below) | Start-up |
| Gateway itself | `REINLY_GATEWAY_TLS_*`, as for the API. Only the API reaches the gateway, so with `REINLY_GATEWAY_INTERNAL_TLS=not_required` it may listen in plain HTTP on the private network | Start-up |
| SDK → API | The SDKs refuse `http://` outside local development | SDK config |

**Private network.** If the database, Redis and gateway sit on a private network you control (for example, the compose network in the staging setup), set `REINLY_INTERNAL_TLS=not_required` (`REINLY_GATEWAY_INTERNAL_TLS` for the gateway). This is a deliberate statement, and it's visible in the deployment files.

## Option 1: a proxy terminates TLS

This is the usual setup. Caddy, nginx, a cloud load balancer or a Kubernetes ingress serves HTTPS and forwards to the API on a private address.

```bash
REINLY_TLS_TERMINATED_BY_PROXY=true
REINLY_HTTP_HOST=127.0.0.1        # or the pod/container address the proxy reaches
```

The staging setup (`infra/environments/staging/`) works this way, with Caddy in front.

## Option 2: the API serves TLS itself

```bash
REINLY_TLS_CERT_FILE=/run/secrets/api.crt     # full chain, PEM
REINLY_TLS_KEY_FILE=/run/secrets/api.key
```

`python -m reinly_server` (the container's default command) then listens with HTTPS, using the platform's TLS defaults (TLS 1.2 or newer on current OpenSSL). Missing files stop the process at start-up, not at the first request.

## Mutual TLS: only agents with your certificate can connect

```bash
REINLY_TLS_CERT_FILE=/run/secrets/api.crt
REINLY_TLS_KEY_FILE=/run/secrets/api.key
REINLY_TLS_CLIENT_CA_FILE=/run/secrets/agents-ca.crt
REINLY_TLS_CLIENT_AUTH=required               # off | optional | required
```

With `required`, the TLS handshake itself refuses any client without a certificate issued by `agents-ca.crt`. A leaked API key alone is then useless from a machine that doesn't also hold an agent certificate. Agents still authenticate with their API key and token as before; mTLS is an extra layer underneath.

Agents configure their side like this:

- **Python SDK:** `Reinly(..., ca_file=..., client_cert_file=..., client_key_file=...)`, or the environment variables `REINLY_CA_FILE`, `REINLY_CLIENT_CERT_FILE` and `REINLY_CLIENT_KEY_FILE`.
- **TypeScript SDK:** pass a `fetch` with an undici dispatcher (see `sdk-typescript/README.md`).

A refused handshake reaches the agent as `GovernanceUnavailable`, and the governed call is not made (fail closed).

**Not yet:** binding a certificate to one specific agent, so that agent A's key is refused with agent B's certificate. Today any certificate from the CA is accepted. Per-agent binding needs the client certificate inside the application, which uvicorn does not expose. Behind a proxy, it needs a decision on how the proxy forwards the certificate and how the API trusts that header. That is a follow-up that needs an ADR, recorded in `docs/security/threat-model.md` (T-13).

## API → gateway mutual TLS

The gateway only accepts signed execution tokens. With mTLS it also refuses connections from anything but the API:

```bash
# gateway
REINLY_GATEWAY_TLS_CERT_FILE=/run/secrets/gateway.crt
REINLY_GATEWAY_TLS_KEY_FILE=/run/secrets/gateway.key
REINLY_GATEWAY_TLS_CLIENT_CA_FILE=/run/secrets/internal-ca.crt
REINLY_GATEWAY_TLS_CLIENT_AUTH=required
# API
REINLY_GATEWAY_URL=https://gateway.internal:8100
REINLY_GATEWAY_CA_FILE=/run/secrets/internal-ca.crt
REINLY_GATEWAY_CLIENT_CERT_FILE=/run/secrets/api-to-gateway.crt
REINLY_GATEWAY_CLIENT_KEY_FILE=/run/secrets/api-to-gateway.key
```

## Making a private CA (example)

For a real deployment, use your organisation's PKI or a tool such as `step-ca` or cert-manager. For a quick test:

```bash
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 \
  -keyout ca.key -out ca.pem -subj "/CN=Reinly agents CA" \
  -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign

# one certificate per agent host
printf 'basicConstraints=CA:FALSE\nextendedKeyUsage=clientAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n' > agent.ext
openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -keyout agent.key -out agent.csr -subj "/CN=agent-host-1"
openssl x509 -req -in agent.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 90 \
  -extfile agent.ext -out agent.pem
```

Keep `ca.key` offline. Certificates need key identifiers (`subjectKeyIdentifier`, `authorityKeyIdentifier`): Python 3.13 rejects certificates without them.

## Tests

- `backend/tests/unit/test_tls.py`:
  - start-up refuses each plaintext link;
  - half-configured TLS is refused;
  - a real uvicorn server with `REINLY_TLS_CLIENT_AUTH=required` admits a client certificate from the CA, and refuses no certificate, another CA's certificate, and a server the client doesn't trust.
- `sdk-python/tests/unit/test_tls.py`: the Python SDK against a mutual-TLS server (certificates made with `openssl`), including the fail-closed cases.
