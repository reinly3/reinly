# Reinly Helm chart (task 18.17)

Deploys the governance API, the execution gateway and a migration job. PostgreSQL and Redis are **not** included: use managed services or your own charts, and give their URLs in the Secrets below.

## What it creates

| Object | Notes |
|---|---|
| API Deployment, Service, HorizontalPodAutoscaler (2–8 replicas), PodDisruptionBudget | Probes on `/readyz` and `/healthz`. Replicas share PostgreSQL and Redis; tested in `backend/tests/integration/test_multi_instance.py` |
| Gateway Deployment, Service (ClusterIP), PodDisruptionBudget | Reachable **only from API pods** (NetworkPolicy, ADR-0005) |
| Migration Job | `alembic upgrade head` as a pre-install/pre-upgrade hook |
| NetworkPolicies | Optional egress restriction for the gateway (`networkPolicy.datastoreEgress`, `gateway.extraEgress`) |
| Ingress (optional) | Terminates TLS in front of the API |
| ServiceMonitor and PrometheusRule (optional) | Need the Prometheus Operator. The alert rules are the same as `infra/observability/alerts.yml` |

**Every container:**
- runs as UID 10001 with a read-only root filesystem;
- has no privilege escalation and drops all capabilities;
- uses the `RuntimeDefault` seccomp profile;
- doesn't mount a service-account token.

`infra/helm/check_rendered.py` checks these rules on the rendered chart in CI.

## Install

```bash
# 1. Secrets (never put them in values files)
kubectl create secret generic reinly-api \
  --from-literal=REINLY_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  --from-literal=REINLY_DATABASE_URL='postgresql://reinly:...@db.internal:5432/reinly' \
  --from-literal=REINLY_REDIS_URL='redis://redis.internal:6379/0'
kubectl create secret generic reinly-gateway \
  --from-literal=REINLY_GATEWAY_DATABASE_URL='postgresql://reinly_gateway:...@db.internal:5432/reinly' \
  --from-literal=REINLY_GATEWAY_KEK="$(python -c 'import os, base64; print(base64.b64encode(os.urandom(32)).decode())')"

# 2. Install
helm install reinly infra/helm/reinly \
  --set ingress.enabled=true --set ingress.host=reinly.example.com --set ingress.tlsSecretName=reinly-tls

# 3. First admin (see the chart's NOTES)
kubectl exec deploy/reinly-reinly-api -- python -m reinly_server.seed
```

The gateway runs commands with the `local` runner only in local environments. Outside them, give it a sandbox profile and file roots through `gateway.extraEnv` (`REINLY_GATEWAY_SANDBOXES`, `REINLY_GATEWAY_FILE_ROOTS`); see `docs/architecture/19-execution-gateway.md`. The terminal sandbox needs a container runtime the gateway can reach, which a hardened pod doesn't have. Plan this per cluster: a sidecar runtime, a separate sandbox node pool, or HTTP/database/git executors only.

## TLS

The defaults state that the Ingress terminates TLS for the API (`api.tlsTerminatedByProxy: true`), and that PostgreSQL, Redis and the gateway are on the cluster network, restricted by NetworkPolicies (`internalTls: not_required`). The API's production checks refuse to start unless one of these is stated or real TLS is configured (`docs/operations/tls.md`).

For `internalTls: required`:
- use `?ssl=require` and `rediss://` URLs in the Secrets;
- mount certificates for the API and the gateway (for example with cert-manager);
- set the `REINLY_TLS_*` and `REINLY_GATEWAY_TLS_*` variables through `extraEnv`.

## Not covered by this chart

- Running PostgreSQL in high availability. Use a managed service or an operator; the failover drill is in `docs/testing/phase-18-performance-resilience.md` §6.
- The dashboard. It's a static build (`dashboard/dist`); serve it from any static host or an nginx Deployment, with a Content-Security-Policy header.
- Validation against a live cluster. CI runs `helm lint --strict` and renders the chart, but nobody has installed it on a cluster yet. Do that first on staging.
