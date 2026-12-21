/**
 * Fetch-based SSE client for the tenant feed (13.1.6, 09-live-events.md).
 *
 * EventSource can't send an Authorization header, and tokens never go in query strings, so
 * this reads `text/event-stream` with fetch. It resumes with Last-Event-ID, drops duplicate
 * IDs (delivery is at least once), backs off between reconnects, refreshes the token on 401,
 * and reports `resync.required` so views reload over REST.
 */
import type { Session } from "../auth/session";

export interface LiveEvent {
  id: string;
  type: string;
  occurred_at: string;
  tenant_id: string;
  data: Record<string, unknown>;
}

export type LiveStatus = "connecting" | "open" | "retrying" | "stopped";

export interface ParsedMessage {
  id?: string;
  event?: string;
  data: string;
  retry?: number;
}

/** Incremental SSE parser: feed it text chunks, get complete messages back. */
export class SseParser {
  private buffer = "";
  private id: string | undefined;
  private event: string | undefined;
  private data: string[] = [];
  private retry: number | undefined;

  push(chunk: string): ParsedMessage[] {
    this.buffer += chunk;
    const out: ParsedMessage[] = [];
    let newline: number;
    while ((newline = this.buffer.search(/\r\n|\r|\n/)) >= 0) {
      const line = this.buffer.slice(0, newline);
      const width = this.buffer.startsWith("\r\n", newline) ? 2 : 1;
      this.buffer = this.buffer.slice(newline + width);
      if (line === "") {
        if (this.data.length || this.retry !== undefined) {
          out.push({ id: this.id, event: this.event, data: this.data.join("\n"), retry: this.retry });
        }
        this.event = undefined;
        this.data = [];
        this.retry = undefined;
        continue;
      }
      if (line.startsWith(":")) continue; // comment / keep-alive
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      let value = colon < 0 ? "" : line.slice(colon + 1);
      if (value.startsWith(" ")) value = value.slice(1);
      if (field === "data") this.data.push(value);
      else if (field === "event") this.event = value;
      else if (field === "id" && !value.includes("\0")) this.id = value;
      else if (field === "retry" && /^\d+$/.test(value)) this.retry = Number(value);
    }
    return out;
  }
}

export interface LiveFeedOptions {
  session: Session;
  onEvent: (event: LiveEvent) => void;
  onResync: () => void;
  onStatus?: (status: LiveStatus) => void;
  fetcher?: typeof fetch;
  /** Injected for tests. */
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
  random?: () => number;
}

const MAX_BACKOFF_MS = 30_000;
const SEEN_LIMIT = 2_000;

function defaultSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    signal.addEventListener("abort", () => {
      clearTimeout(timer);
      resolve();
    });
  });
}

export class LiveFeed {
  private lastEventId: string | null = null;
  private readonly seen = new Set<string>();
  private readonly abort = new AbortController();
  private retryMs = 3_000;
  private failures = 0;
  private readonly opts: Required<Omit<LiveFeedOptions, "onStatus">> &
    Pick<LiveFeedOptions, "onStatus">;

  constructor(options: LiveFeedOptions) {
    this.opts = {
      fetcher: (...args) => fetch(...args),
      sleep: defaultSleep,
      random: Math.random,
      ...options,
    };
  }

  /** Run until stop(). Never throws. */
  async run(): Promise<void> {
    const { signal } = this.abort;
    while (!signal.aborted) {
      this.status(this.failures ? "retrying" : "connecting");
      const outcome = await this.connectOnce(signal);
      if (signal.aborted) break;
      if (outcome === "unauthorised") {
        if (!(await this.opts.session.refresh())) break; // session ended: stop quietly
        continue;
      }
      if (outcome === "failed") this.failures += 1;
      else this.failures = 0; // a stream that was open and ended normally: reconnect at once
      if (this.failures) await this.opts.sleep(this.backoff(), signal);
    }
    this.status("stopped");
  }

  stop(): void {
    this.abort.abort();
  }

  backoff(): number {
    const exp = Math.min(MAX_BACKOFF_MS, this.retryMs * 2 ** Math.max(0, this.failures - 1));
    return Math.round(exp / 2 + (this.opts.random() * exp) / 2); // "equal jitter"
  }

  private status(status: LiveStatus): void {
    this.opts.onStatus?.(status);
  }

  private async connectOnce(signal: AbortSignal): Promise<"ended" | "failed" | "unauthorised"> {
    const token = this.opts.session.token;
    if (!token) return "unauthorised";
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
      Authorization: `Bearer ${token}`,
    };
    if (this.lastEventId) headers["Last-Event-ID"] = this.lastEventId;
    let response: Response;
    try {
      response = await this.opts.fetcher("/v1/events/stream", { headers, signal, cache: "no-store" });
    } catch {
      return "failed";
    }
    if (response.status === 401) return "unauthorised";
    if (!response.ok || !response.body) return "failed";
    this.status("open");
    const parser = new SseParser();
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) return "ended";
        for (const message of parser.push(value)) this.handle(message);
      }
    } catch {
      return signal.aborted ? "ended" : "failed";
    } finally {
      reader.releaseLock();
    }
  }

  private handle(message: ParsedMessage): void {
    if (message.retry !== undefined) this.retryMs = Math.max(500, message.retry);
    if (!message.data) return;
    let event: LiveEvent;
    try {
      event = JSON.parse(message.data) as LiveEvent;
    } catch {
      return; // ignore malformed data rather than stopping the feed
    }
    const id = message.id ?? event.id;
    if (id) {
      this.lastEventId = id;
      if (this.seen.has(id)) return;
      this.seen.add(id);
      if (this.seen.size > SEEN_LIMIT) {
        const oldest = this.seen.values().next().value;
        if (oldest !== undefined) this.seen.delete(oldest);
      }
    }
    if (event.type === "resync.required") {
      this.opts.onResync();
      return;
    }
    if (event.type === "auth.expired") return; // the stream ends next; run() refreshes on 401
    this.opts.onEvent(event);
  }
}
