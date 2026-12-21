import { useState } from "react";
import { Navigate, useLocation } from "react-router-dom";

import { ApiError, describeError } from "../api/problem";
import { useSession } from "../auth/SessionProvider";

export function LoginPage() {
  const { session, user, endedReason } = useSession();
  const location = useLocation();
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
      {endedReason && !error && (
        <p className="muted" role="status">
          {endedReason}
        </p>
      )}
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
