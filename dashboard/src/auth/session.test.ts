import { describe, expect, it, vi } from "vitest";

import { authorisedFetch } from "../api/client";
import { json, problem, user } from "../test/harness";
import { can, Session } from "./session";

function tokens(n: number) {
  return { access_token: `access-${n}`, refresh_token: `refresh-${n}`, expires_in: 900, user: user("approver") };
}

describe("Session", () => {
  it("keeps tokens in memory only", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const session = new Session(vi.fn(async () => json(tokens(1))));
    const signedIn = await session.login("ana@example.test", "correct horse");
    expect(signedIn.role).toBe("approver");
    expect(session.token).toBe("access-1");
    expect(setItem).not.toHaveBeenCalled();
    expect(document.cookie).toBe("");
  });

  it("shares one refresh between concurrent callers (refresh tokens are single-use)", async () => {
    let n = 1;
    const fetcher = vi.fn(async (url: RequestInfo | URL) => {
      if (String(url).endsWith("/login")) return json(tokens(1));
      n += 1;
      return json(tokens(n));
    });
    const session = new Session(fetcher);
    await session.login("a@example.test", "pw");
    const results = await Promise.all([session.refresh(), session.refresh(), session.refresh()]);
    expect(results).toEqual([true, true, true]);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(session.token).toBe("access-2");
  });

  it("ends the session when the refresh is refused", async () => {
    const fetcher = vi.fn(async (url: RequestInfo | URL) =>
      String(url).endsWith("/login") ? json(tokens(1)) : problem(401, "AUTH_TOKEN_EXPIRED"),
    );
    const session = new Session(fetcher);
    await session.login("a@example.test", "pw");
    expect(await session.refresh()).toBe(false);
    expect(session.token).toBeNull();
    expect(session.snapshot).toEqual({ user: null, endedReason: "Your session ended. Sign in again." });
  });

  it("reports a wrong password as an API error and stays signed out", async () => {
    const session = new Session(vi.fn(async () => problem(401, "AUTH_INVALID_CREDENTIALS")));
    await expect(session.login("a@example.test", "wrong")).rejects.toMatchObject({ status: 401 });
    expect(session.snapshot.user).toBeNull();
  });
});

describe("authorisedFetch", () => {
  it("refreshes once on 401 and retries the same request with its body", async () => {
    const session = new Session(vi.fn(async (url: RequestInfo | URL) => json(tokens(String(url).endsWith("/login") ? 1 : 2))));
    await session.login("a@example.test", "pw");
    const seen: { auth: string | null; body: string }[] = [];
    const base = vi.fn(async (request: RequestInfo | URL) => {
      const r = request as Request;
      seen.push({ auth: r.headers.get("Authorization"), body: await r.text() });
      return seen.length === 1 ? problem(401, "AUTH_TOKEN_EXPIRED") : json({ ok: true });
    });
    const response = await authorisedFetch(session, base)(
      new Request("http://test/v1/approvals/x/approve", { method: "POST", body: '{"reason":"fine"}' }),
    );
    expect(response.status).toBe(200);
    expect(seen).toEqual([
      { auth: "Bearer access-1", body: '{"reason":"fine"}' },
      { auth: "Bearer access-2", body: '{"reason":"fine"}' },
    ]);
  });

  it("does not loop when the refresh fails", async () => {
    const session = new Session(vi.fn(async (url: RequestInfo | URL) => (String(url).endsWith("/login") ? json(tokens(1)) : problem(401, "X"))));
    await session.login("a@example.test", "pw");
    const base = vi.fn(async () => problem(401, "AUTH_TOKEN_EXPIRED"));
    const response = await authorisedFetch(session, base)(new Request("http://test/v1/agents"));
    expect(response.status).toBe(401);
    expect(base).toHaveBeenCalledTimes(1);
    expect(session.token).toBeNull();
  });
});

describe("role permissions mirror the API's x-roles", () => {
  it.each([
    ["superadmin", true, true, true, true],
    ["approver", true, false, false, false],
    ["auditor", false, false, false, true],
  ] as const)("%s", (role, approve, manage, stop, audit) => {
    expect(can.approve(role)).toBe(approve);
    expect(can.manageAgents(role)).toBe(manage);
    expect(can.stopAll(role)).toBe(stop);
    expect(can.readAudit(role)).toBe(audit);
  });
});
