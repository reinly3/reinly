import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";

import { ApiError, describeError } from "../api/problem";
import { useSession } from "../auth/SessionProvider";

interface SsoConfig {
  enabled: boolean;
  label: string;
  password_login: boolean;
}

/** Why single sign-on failed, in words (reasons come from the API's callback redirect). */
export const SSO_ERRORS: Record<string, string> = {
  no_account: "Your identity provider signed you in, but there's no Reinly account for you. Ask an administrator.",
  disabled: "Your Reinly account is disabled.",
  no_role: "None of your groups gives access to Reinly.",
  identity_conflict: "Your Reinly account is linked to a different identity. Ask an administrator.",
  idp_unavailable: "Reinly couldn't reach the identity provider. Try again in a moment.",
  idp_error: "The identity provider didn't sign you in.",
  handoff_invalid: "That sign-in link has expired. Sign in again.",
};

function useSsoConfig() {
  return useQuery({
    queryKey: ["sso-config"],
    queryFn: async (): Promise<SsoConfig> => {
      const response = await fetch("/v1/admin/auth/oidc/config");
      if (!response.ok) return { enabled: false, label: "", password_login: true };
      return (await response.json()) as SsoConfig;
    },
    staleTime: Infinity,
    retry: false,
  });
}

export function LoginPage() {
  const { session, user, endedReason } = useSession();
  const location = useLocation();
  const sso = useSsoConfig().data;
  const ssoError = new URLSearchParams(location.search).get("sso_error");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (user) {
    const from = (location.state as { from?: string } | null)?.from ?? "/";
    return <Navigate to={from} replace />;
  }

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await session.login(email.trim(), password);
    } catch (err) {
      setPassword("");
      setError(
        err instanceof ApiError && err.status === 401
          ? "That email and password don't match. After several failed tries the account is locked for a few minutes."
          : describeError(err),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="login">
      <h1 style={{ fontSize: "var(--text-xl)", marginBottom: "var(--space-4)" }}>Sign in to Reinly</h1>
      {ssoError && (
        <p className="err" role="alert">
          {SSO_ERRORS[ssoError] ?? "Single sign-on didn't work. Try again, or ask an administrator."}
        </p>
      )}
      {sso?.enabled && (
        <a
          className="btn-primary"
          href={`/v1/admin/auth/oidc/start?next=${encodeURIComponent((location.state as { from?: string } | null)?.from ?? "/")}`}
          style={{ display: "block", textAlign: "center", marginBottom: "var(--space-4)" }}
        >
          {sso.label || "Single sign-on"}
        </a>
      )}
      {endedReason && !error && (
        <p className="muted" role="status">
          {endedReason}
        </p>
      )}
      {sso?.enabled && !sso.password_login && <p className="muted">Password sign-in is for emergency accounts only.</p>}
      <form onSubmit={submit} noValidate>
        <div className="field">
          <label htmlFor="email">Email</label>
          <input id="email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="password">Password</label>
          <input
            id="password"
            type="password"
            autoComplete="current-password"
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </div>
        {error && (
          <p className="err" role="alert">
            {error}
          </p>
        )}
        <button type="submit" className="btn-primary" disabled={busy || !email || !password} style={{ width: "100%" }}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </main>
  );
}

/** Where the SSO callback lands: `/login/sso#handoff=…&next=…`. Trades the code, then moves on. */
export function SsoLandingPage() {
  const { session } = useSession();
  const navigate = useNavigate();
  const [error, setError] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const params = new URLSearchParams(window.location.hash.slice(1));
    const handoff = params.get("handoff");
    const next = params.get("next") ?? "/";
    window.history.replaceState(null, "", window.location.pathname); // drop the code from the URL
    if (!handoff) {
      navigate("/login?sso_error=handoff_invalid", { replace: true });
      return;
    }
    session
      .loginWithHandoff(handoff)
      .then(() => navigate(next.startsWith("/") && !next.startsWith("//") ? next : "/", { replace: true }))
      .catch((err: unknown) => setError(describeError(err)));
  }, [session, navigate]);

  return (
    <main className="login">
      <h1 style={{ fontSize: "var(--text-xl)" }}>Signing you in…</h1>
      {error && (
        <p className="err" role="alert">
          {error} <a href="/login">Back to sign-in</a>
        </p>
      )}
    </main>
  );
}
