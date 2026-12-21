import { describe, expect, it, vi } from "vitest";

import { Session } from "../auth/session";
import { LiveFeed, SseParser, type LiveEvent } from "./sse";

describe("SseParser", () => {
  it("assembles messages split across chunks and line endings", () => {
    const parser = new SseParser();
    expect(parser.push("id: 1-0\nevent: action.decided\nda")).toEqual([]);
    const out = parser.push('ta: {"a":1}\r\n\r\n: keep-alive\n\nretry: 3000\n\n');
    expect(out).toEqual([
      { id: "1-0", event: "action.decided", data: '{"a":1}', retry: undefined },
      { id: "1-0", event: undefined, data: "", retry: 3000 },
    ]);
  });

  it("joins multi-line data and ignores comments", () => {
    const parser = new SseParser();
    expect(parser.push(": hello\ndata: one\ndata: two\n\n")).toEqual([
      { id: undefined, event: undefined, data: "one\ntwo", retry: undefined },
    ]);
  });
});

function streamOf(text: string): Response {
  return new Response(text, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

function frame(id: string, type: string, data: Record<string, unknown> = {}): string {
  const envelope: LiveEvent = { id, type, occurred_at: "2026-12-21T00:00:00.000Z", tenant_id: "ten_x", data };
  return `id: ${id}\nevent: ${type}\ndata: ${JSON.stringify(envelope)}\n\n`;
}

function signedInSession(refreshResult = true): Session {
  const session = new Session();
  Object.defineProperty(session, "token", { get: () => "tok" });
  vi.spyOn(session, "refresh").mockResolvedValue(refreshResult);
  return session;
}

describe("LiveFeed", () => {
  it("delivers events once, resumes with Last-Event-ID and reports resyncs", async () => {
    const events: string[] = [];
    const onResync = vi.fn();
    const headers: (string | null)[] = [];
    let connection = 0;
    let feed: LiveFeed | null = null;
    const fetcher = vi.fn(async (_url: RequestInfo | URL, init?: RequestInit) => {
      const h = new Headers(init?.headers);
      headers.push(h.get("Last-Event-ID"));
      expect(h.get("Authorization")).toBe("Bearer tok");
      connection += 1;
      if (connection === 1) return streamOf("retry: 500\n\n" + frame("1-0", "action.proposed") + frame("2-0", "action.decided"));
      if (connection === 2) return streamOf(frame("2-0", "action.decided") + frame("3-0", "resync.required") + frame("4-0", "approval.requested"));
      feed?.stop();
      return streamOf("");
    });
    feed = new LiveFeed({
      session: signedInSession(),
      fetcher,
      onEvent: (e) => events.push(e.id),
      onResync,
      sleep: async () => undefined,
    });
    await feed.run();
    expect(events).toEqual(["1-0", "2-0", "4-0"]); // 2-0 redelivered once: dropped
    expect(onResync).toHaveBeenCalledTimes(1);
    expect(headers).toEqual([null, "2-0", "4-0"]);
  });

  it("refreshes the token on 401 and stops when the session has ended", async () => {
    const session = signedInSession(false);
    const statuses: string[] = [];
    const fetcher = vi.fn(async () => new Response(null, { status: 401 }));
    const feed = new LiveFeed({ session, fetcher, onEvent: vi.fn(), onResync: vi.fn(), onStatus: (s) => statuses.push(s) });
    await feed.run();
    expect(session.refresh).toHaveBeenCalledTimes(1);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(statuses.at(-1)).toBe("stopped");
  });

  it("backs off with growing, capped, jittered delays after failures", async () => {
    const delays: number[] = [];
    let feed: LiveFeed | null = null;
    const fetcher = vi.fn(async () => {
      if (delays.length >= 6) feed?.stop();
      return new Response(null, { status: 503 });
    });
    feed = new LiveFeed({
      session: signedInSession(),
      fetcher,
      onEvent: vi.fn(),
      onResync: vi.fn(),
      random: () => 1, // upper end of the jitter range
      sleep: async (ms) => void delays.push(ms),
    });
    await feed.run();
    expect(delays.slice(0, 6)).toEqual([3000, 6000, 12000, 24000, 30000, 30000]);
  });

  it("ignores malformed data instead of stopping", async () => {
    const events: string[] = [];
    let feed: LiveFeed | null = null;
    let n = 0;
    const fetcher = vi.fn(async () => {
      n += 1;
      if (n > 1) feed?.stop();
      return streamOf("id: 9-0\ndata: {not json\n\n" + frame("10-0", "agent.registered"));
    });
    feed = new LiveFeed({ session: signedInSession(), fetcher, onEvent: (e) => events.push(e.id), onResync: vi.fn(), sleep: async () => undefined });
    await feed.run();
    expect(events).toEqual(["10-0"]);
  });
});
