/**
 * HTTP transport: agent tokens, retries with backoff, circuit breaker.
 *
 * - **Tokens:** the API key is exchanged for a short-lived agent token (`POST /v1/auth/token`),
 *   refreshed a minute before expiry and once more if the API says it expired. The API key is
 *   only ever sent to that endpoint.
 * - **Retries:** only idempotent requests (reads, and proposals, which always carry an
 *   idempotency key) are retried, on network errors, 429 (honouring `Retry-After`) and
 *   502/503/504, with exponential backoff and jitter.
 * - **Circuit breaker:** after repeated infrastructure failures, calls fail at once with
 *   `GovernanceUnavailable` for a while; then one trial request is let through.
 *
 * Every failure ends in an error. Nothing here ever returns "allowed" on its own.
 */

import type { ReinlyConfig } from "./config.js";
import {
  AuthenticationError,
  GovernanceUnavailable,
  RateLimited,
  type ReinlyError,
  fromProblem,
} from "./errors.js";
import { VERSION } from "./version.js";

const RETRY_STATUSES = new Set([429, 502, 503, 504]);
const TOKEN_MARGIN_MS = 60_000;

export interface Response {
  status: number;
  body: unknown;
  requestId: string | null;
  retryAfter: string | null;
}

export class CircuitBreaker {
  private failures = 0;
  private openedAt: number | null = null;

  constructor(
    private readonly threshold: number,
    private readonly resetMs: number,
    private readonly now: () => number = () => Date.now(),
  ) {}

  before(): void {
    if (this.openedAt === null) return;
    if (this.now() - this.openedAt < this.resetMs) {
      throw new GovernanceUnavailable(
        "Reinly is unavailable (circuit open); the governed call was not made",
        { code: "CIRCUIT_OPEN" },
      );
    }
    this.openedAt = null; // half open: let one request try
    this.failures = this.threshold - 1;
  }

  success(): void {
    this.failures = 0;
    this.openedAt = null;
  }

  failure(): void {
    this.failures += 1;
    if (this.failures >= this.threshold) this.openedAt = this.now();
  }

  get isOpen(): boolean {
    return this.openedAt !== null && this.now() - this.openedAt < this.resetMs;
  }
}

export interface RequestOptions {
  body?: unknown;
  params?: Record<string, string | number | undefined>;
  idempotent?: boolean;
  /** Extra seconds to wait (server long-poll). */
  extraTimeout?: number;
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export class Transport {
  readonly breaker: CircuitBreaker;
  agentId: string | null = null;
  private token: string | null = null;
  private tokenExpires = 0;
  private tokenPromise: Promise<string> | null = null;
  readonly userAgent = `reinly-typescript/${VERSION}`;

  constructor(private readonly config: ReinlyConfig) {
    this.breaker = new CircuitBreaker(config.circuitFailureThreshold, config.circuitResetSeconds * 1000);
  }

  /** The agent token, exchanging the API key when needed (one exchange at a time). */
  async getToken(force = false): Promise<string> {
    if (!force && this.token && Date.now() < this.tokenExpires - TOKEN_MARGIN_MS) return this.token;
    if (this.tokenPromise && !force) return this.tokenPromise;
    const exchange = (async () => {
      const response = await this.send("POST", "/v1/auth/token", undefined, undefined, {
        headers: { Authorization: `Bearer ${this.config.apiKey}` },
        timeoutMs: this.config.readTimeout * 1000,
      });
      const body = isRecord(response.body) ? response.body : {};
      if (response.status !== 200 || typeof body["access_token"] !== "string") {
        throw this.error(response);
      }
      this.token = body["access_token"];
      this.tokenExpires = Date.now() + Number(body["expires_in"] ?? 900) * 1000;
      this.agentId = typeof body["agent_id"] === "string" ? body["agent_id"] : null;
      return this.token;
    })();
    this.tokenPromise = exchange;
    try {
      return await exchange;
    } finally {
      this.tokenPromise = null;
    }
  }

  /** An authenticated request. Resolves with 2xx responses; rejects for everything else. */
  async request(method: string, path: string, options: RequestOptions = {}): Promise<Response> {
    const retryable = options.idempotent ?? method === "GET";
    const attempts = this.config.devFastFail ? 1 : 1 + (retryable ? this.config.maxRetries : 0);
    let last: ReinlyError | null = null;
    let refreshed = false;
    for (let attempt = 1; attempt <= attempts; attempt++) {
      if (!this.config.devFastFail) this.breaker.before();
      let response: Response;
      try {
        const token = await this.getToken();
        response = await this.send(method, path, options.body, options.params, {
          headers: { Authorization: `Bearer ${token}` },
          timeoutMs: (this.config.readTimeout + (options.extraTimeout ?? 0)) * 1000,
        });
      } catch (error) {
        if (!(error instanceof GovernanceUnavailable)) throw error;
        this.breaker.failure();
        last = error;
        await this.pause(attempt, null, attempts);
        continue;
      }
      if (response.status === 401 && !refreshed) {
        refreshed = true;
        attempt -= 1; // a token refresh is not a retry
        await this.getToken(true);
        continue;
      }
      if (RETRY_STATUSES.has(response.status)) {
        const failure = this.error(response);
        if (response.status !== 429) this.breaker.failure();
        last = failure;
        await this.pause(attempt, failure instanceof RateLimited ? failure.retryAfter : null, attempts);
        continue;
      }
      this.breaker.success();
      if (response.status >= 200 && response.status < 300) return response;
      throw this.error(response);
    }
    if (last === null) throw new GovernanceUnavailable("no request was made");
    throw last;
  }

  private async pause(attempt: number, retryAfter: number | null, attempts: number): Promise<void> {
    if (attempt >= attempts) return;
    let delay = Math.min(this.config.backoffMax, this.config.backoffBase * 2 ** (attempt - 1));
    delay *= 0.5 + Math.random() / 2; // jitter, not security
    if (retryAfter !== null) delay = Math.max(delay, Math.min(retryAfter, 30));
    await sleep(delay * 1000);
  }

  private async send(
    method: string,
    path: string,
    body: unknown,
    params: Record<string, string | number | undefined> | undefined,
    options: { headers: Record<string, string>; timeoutMs: number },
  ): Promise<Response> {
    const url = new URL(this.config.baseUrl.replace(/\/+$/, "") + path);
    for (const [key, value] of Object.entries(params ?? {})) {
      if (value !== undefined) url.searchParams.set(key, String(value));
    }
    const headers: Record<string, string> = {
      Accept: "application/json",
      "User-Agent": this.userAgent,
      ...options.headers,
    };
    const init: RequestInit = { method, headers, signal: AbortSignal.timeout(options.timeoutMs), redirect: "error" };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let raw: globalThis.Response;
    let text: string;
    try {
      raw = await this.config.fetch(url, init);
      text = await raw.text();
    } catch (error) {
      const kind = error instanceof Error ? error.name : "Error";
      throw new GovernanceUnavailable(
        `Reinly could not be reached (${kind}); the governed call was not made`,
        { code: "GOVERNANCE_UNAVAILABLE" },
      );
    }
    let parsed: unknown = null;
    if (text) {
      try {
        parsed = JSON.parse(text);
      } catch {
        parsed = { detail: text.slice(0, 200) };
      }
    }
    return {
      status: raw.status,
      body: parsed,
      requestId: raw.headers.get("X-Request-ID"),
      retryAfter: raw.headers.get("Retry-After"),
    };
  }

  error(response: Response): ReinlyError {
    const body = isRecord(response.body) ? { ...response.body } : {};
    if (response.status === 429 && response.retryAfter && body["retry_after"] === undefined) {
      body["retry_after"] = response.retryAfter;
    }
    const error = fromProblem(response.status, body, response.requestId);
    if (response.status === 401 && !(error instanceof AuthenticationError)) {
      return new AuthenticationError(error.message, { code: error.code, payload: body });
    }
    if (this.config.devFastFail && error instanceof GovernanceUnavailable) {
      return new GovernanceUnavailable(`${error.message} (is the Reinly API running at ${this.config.baseUrl}?)`, {
        code: error.code,
        payload: body,
      });
    }
    return error;
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
