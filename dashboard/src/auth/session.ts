/**
 * Admin session (13.1.4).
 *
 * Tokens are kept in memory only, never in localStorage or sessionStorage, so a script that
 * runs in the page later can't read a stored token, and closing or reloading the tab ends the
 * session. The access token is refreshed shortly before it expires; the refresh token is
 * rotated on every refresh (server side). If a refresh fails the session ends and the user
 * signs in again.
 */
import { ApiError, problemFrom } from "../api/problem";
import type { components } from "../api/schema";

export type User = components["schemas"]["User"];
export type Role = User["role"];
type AdminTokens = components["schemas"]["AdminTokens"];

export interface SessionState {
  user: User | null;
  /** Why the last session ended, shown on the sign-in page. */
  endedReason: string | null;
}

type Listener = (state: SessionState) => void;

/** Refresh when this fraction of the access token's lifetime has passed. */
const REFRESH_AT = 0.8;

export class Session {
  private accessToken: string | null = null;
  private refreshToken: string | null = null;
  private refreshTimer: ReturnType<typeof setTimeout> | null = null;
  private inflight: Promise<boolean> | null = null;
  private state: SessionState = { user: null, endedReason: null };
  private readonly listeners = new Set<Listener>();
  private readonly fetcher: typeof fetch;

  constructor(fetcher: typeof fetch = (...args) => fetch(...args)) {
    this.fetcher = fetcher;
  }

  get snapshot(): SessionState {
    return this.state;
  }

  get token(): string | null {
    return this.accessToken;
  }

  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  async login(email: string, password: string): Promise<User> {
    const response = await this.post("/v1/admin/auth/login", { email, password });
    if (!response.ok) throw await problemFrom(response);
    const tokens = (await response.json()) as AdminTokens;
    this.accept(tokens);
    return tokens.user;
  }

  /** Single sign-on: trade the one-time handoff code from the SSO callback for tokens. */
  async loginWithHandoff(handoff: string): Promise<User> {
    const response = await this.post("/v1/admin/auth/oidc/exchange", { handoff });
    if (!response.ok) throw await problemFrom(response);
    const tokens = (await response.json()) as AdminTokens;
    this.accept(tokens);
    return tokens.user;
  }

  /**
   * Get a new access token. Concurrent callers share one request, because the refresh token
   * is single-use: two parallel refreshes would make the second one fail.
   */
  refresh(): Promise<boolean> {
    if (this.inflight) return this.inflight;
    const token = this.refreshToken;
    if (!token) return Promise.resolve(false);
    this.inflight = (async () => {
      try {
        const response = await this.post("/v1/admin/auth/refresh", { refresh_token: token });
        if (!response.ok) {
          this.end("Your session ended. Sign in again.");
          return false;
        }
        this.accept((await response.json()) as AdminTokens);
        return true;
      } catch {
        this.end("Reinly couldn't renew your session. Sign in again.");
        return false;
      } finally {
        this.inflight = null;
      }
    })();
    return this.inflight;
  }

  async logout(): Promise<void> {
    const token = this.accessToken;
    this.end(null);
    if (token) {
      try {
        await this.fetcher("/v1/admin/auth/logout", {
          method: "POST",
          headers: { Authorization: `Bearer ${token}` },
        });
      } catch {
        // The local session is already gone; the server session expires on its own.
      }
    }
  }

  /** Forget everything, e.g. after a refresh failed. */
  end(reason: string | null): void {
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    this.refreshTimer = null;
    this.accessToken = null;
    this.refreshToken = null;
    this.emit({ user: null, endedReason: reason });
  }

  private accept(tokens: AdminTokens): void {
    this.accessToken = tokens.access_token;
    this.refreshToken = tokens.refresh_token;
    if (this.refreshTimer) clearTimeout(this.refreshTimer);
    const delayMs = Math.max(5, tokens.expires_in * REFRESH_AT) * 1000;
    this.refreshTimer = setTimeout(() => void this.refresh(), delayMs);
    this.emit({ user: tokens.user, endedReason: null });
  }

  private emit(state: SessionState): void {
    this.state = state;
    for (const listener of this.listeners) listener(state);
  }

  private async post(path: string, body: unknown): Promise<Response> {
    try {
      return await this.fetcher(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch {
      throw new ApiError(0, { title: "Network error" });
    }
  }
}

/** What each role may do in the dashboard; mirrors the API's x-roles (the API enforces them). */
export const can = {
  approve: (role: Role) => role === "superadmin" || role === "approver",
  manageAgents: (role: Role) => role === "superadmin",
  stopAll: (role: Role) => role === "superadmin",
  readAudit: (role: Role) => role === "superadmin" || role === "auditor",
};
