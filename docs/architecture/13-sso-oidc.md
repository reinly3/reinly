# 13 — SSO / OIDC login for the dashboard

Status: **implemented in Phase 17 (task 17.11)**. The design was task 4.2.5. Code: `backend/src/reinly_server/auth/oidc.py` and routes `/v1/admin/auth/oidc/*`; the dashboard has a sign-in button and a `/login/sso` page. Tests: `tests/integration/test_sso.py`, which runs against a fake IdP with real RSA signatures.

**Differences from the design below** (please review):

- **Configuration is per deployment, not per tenant** (§4). The `REINLY_OIDC_*` settings configure one IdP. A login can reach any tenant through the user it maps to, and just-in-time users are created in `REINLY_OIDC_JIT_TENANT_ID`. Per-tenant IdPs would need a table and a client-secret store, and can follow when a hosted multi-tenant deployment needs them.
- **Tokens never travel in a URL.** After the callback, the browser goes to `<dashboard>/login/sso#handoff=…`. The handoff is a one-time code for the verified user, valid for 60 s. The dashboard trades it at `POST /v1/admin/auth/oidc/exchange`, and the session is only created then.
- **No new library.** `pyjwt[crypto]`, which is already a dependency, verifies the token against keys fetched with `httpx`, so there is no `authlib` and no ADR for it.
- **Break-glass** is a list of e-mails, `REINLY_OIDC_BREAK_GLASS_EMAILS`. While `REINLY_OIDC_REQUIRE_SSO` is on, their password logins are audited with `break_glass: true`.
- **Group mapping:** when it's configured and none of the user's groups maps to a role, the login is refused (`no_role`).

## 1. Goal

Dashboard users sign in through the organisation's identity provider (Okta, Microsoft Entra ID, Google Workspace, Keycloak) with OpenID Connect. Access follows the company's existing accounts: when someone leaves and is disabled in the IdP, they can no longer reach Reinly.

Agents are **not** in scope: they keep API keys and agent tokens.

## 2. Flow

Authorization Code flow with PKCE, handled by the API (the dashboard is a public client and holds no IdP secret):

```mermaid
sequenceDiagram
    participant B as Browser (dashboard)
    participant API as Reinly API
    participant IdP as Identity provider
    B->>API: GET /v1/admin/auth/oidc/start
    API->>API: state, nonce, PKCE verifier (Redis, 10 min)
    API-->>B: 302 to IdP /authorize (state, nonce, code_challenge)
    B->>IdP: sign in (+ MFA, the IdP's policy)
    IdP-->>B: 302 to /v1/admin/auth/oidc/callback?code&state
    B->>API: callback
    API->>API: check state (single use)
    API->>IdP: POST /token (code, code_verifier, client secret)
    IdP-->>API: id_token (+ access_token)
    API->>API: verify id_token: signature (JWKS), iss, aud, exp, nonce
    API->>API: map to a Reinly user (section 3), create session
    API-->>B: same AdminTokens as password login
```

After the callback, everything is as today: the same `user_sessions` row, access token and refresh token, logout and role checks.

## 3. Mapping identities to users

| Rule | Why |
|---|---|
| Match on (`iss`, `sub`), stored on the user (new columns `oidc_issuer`, `oidc_subject`, unique together). The e-mail is only used to link an existing account the first time, and only if the IdP says `email_verified: true`. | `sub` is stable; e-mails change and can be reassigned |
| No automatic account creation by default. Optional just-in-time creation with role `auditor` (least privilege) for one allowed e-mail domain. | An IdP login alone must not grant approval rights |
| Roles stay in Reinly by default. Optional mapping from an IdP group claim (e.g. `reinly-approvers` → `approver`) is re-evaluated at each login. | Separation of duties stays visible in Reinly's audit log |
| `password_hash = NULL` for SSO-only users (the column already allows it), so password login is impossible for them. | One way in per user |
| A break-glass local superadmin with a password stays available (stored offline), in case the IdP is down. Its use is audited and alerted. | Fail-closed must not lock everyone out of the emergency controls |

## 4. Configuration (per tenant)

`oidc_issuer` (discovery URL), `client_id`, `client_secret` (secret store, never returned by the API), `allowed_email_domains`, `group_claim`, `group_role_map`, `jit_provisioning` (off by default), `require_sso` (disables password login for everyone except break-glass).

## 5. Security checks (must all pass, else the login fails)

* `state` matches and is used once; `nonce` matches the id_token; PKCE `S256` only.
* id_token signature verified against the IdP's JWKS (cached, refreshed on unknown `kid`); algorithms limited to RS256/ES256/EdDSA; `none` and HS* refused.
* `iss` equals the configured issuer exactly; `aud` contains our `client_id`; `exp`/`iat` within 60 s skew.
* The Reinly user is `active`. Disabled in Reinly means no login, even with a valid IdP session.
* Login attempts go through the same per-IP rate limit; results produce the same audit events (`auth.login_succeeded` with `method: "oidc"`, `auth.login_failed` with the reason).

## 6. Hooks in the MVP code

* `AdminAuthService._new_session` issues tokens for any authenticated `User`. The OIDC callback calls it after mapping the identity, so sessions, refresh rotation and logout need no changes.
* `users.password_hash` is nullable; `verify_password(None, …)` is always false.
* Library choice at implementation time: `authlib` (maintained, supports PKCE and JWKS), to be confirmed in an ADR.

## 7. Out of scope

SAML, SCIM provisioning (could follow v1), and SSO for agents.
