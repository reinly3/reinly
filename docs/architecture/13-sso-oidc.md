# 13 — SSO / OIDC login for the dashboard (design only)

Status: **design for task 4.2.5**. Not implemented in the MVP. Implementation is US-AUTH-06 (beta). Nothing here changes the MVP code paths; the hooks below are where it plugs in.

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
