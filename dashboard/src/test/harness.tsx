import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

import { makeQueryClient } from "../App";
import { Session, type Role, type User } from "../auth/session";
import { SessionProvider } from "../auth/SessionProvider";
import { ToastProvider } from "../components/Toast";

export interface Call {
  method: string;
  path: string;
  body: unknown;
  headers: Headers;
}

type Handler = (call: Call) => Response | Promise<Response>;

export function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

export function problem(status: number, code: string, detail = code): Response {
  return new Response(JSON.stringify({ status, code, title: code, detail }), {
    status,
    headers: { "Content-Type": "application/problem+json" },
  });
}

/**
 * Replace global fetch with a router: "METHOD /path" -> handler. Unknown routes answer 404 so a
 * test fails loudly instead of hanging. Returns the list of calls made.
 */
export function mockFetch(routes: Record<string, Handler>) {
  const calls: Call[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : new Request(new URL(String(input), "http://test"), init);
    const url = new URL(request.url, "http://test");
    const text = request.method === "GET" ? "" : await request.text();
    const call: Call = {
      method: request.method,
      path: url.pathname + url.search,
      body: text ? (JSON.parse(text) as unknown) : undefined,
      headers: request.headers,
    };
    calls.push(call);
    const key = `${request.method} ${url.pathname}`;
    const handler = routes[`${key}${url.search}`] ?? routes[key];
    if (!handler) return problem(404, "NOT_FOUND", `no mock for ${key}`);
    return handler(call);
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

export function user(role: Role = "superadmin"): User {
  return {
    user_id: "usr_01JFAKEUSER000000000000000",
    email: `${role}@example.test`,
    display_name: role === "superadmin" ? "Sam" : role === "approver" ? "Ana" : "Aud",
    role,
    status: "active",
    last_login_at: null,
  };
}

/** A session that is already signed in, without a network call. */
export function signedIn(role: Role = "superadmin"): Session {
  const session = new Session();
  (session as unknown as { accept: (t: unknown) => void }).accept({
    access_token: "test-access-token",
    refresh_token: "test-refresh-token",
    expires_in: 900,
    user: user(role),
  });
  return session;
}

export function renderWith(ui: ReactNode, { session = signedIn(), path = "/" }: { session?: Session; path?: string } = {}) {
  const queryClient = makeQueryClient();
  queryClient.setDefaultOptions({ queries: { retry: false, staleTime: 0 }, mutations: { retry: false } });
  const result = render(
    <SessionProvider session={session}>
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
        </ToastProvider>
      </QueryClientProvider>
    </SessionProvider>,
  );
  return { ...result, session, queryClient };
}
