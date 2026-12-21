/**
 * Typed API client (13.1.3), generated from docs/architecture/api/openapi.yaml.
 *
 * `npm run gen:api` regenerates src/api/schema.d.ts; `npm run check:api` (in CI) fails when the
 * committed types drift from the spec. Every request carries the admin access token. A 401
 * triggers one refresh and one retry; if that fails the session ends.
 */
import createClient from "openapi-fetch";

import type { Session } from "../auth/session";
import { ApiError, type Problem } from "./problem";
import type { paths } from "./schema";

export type Api = ReturnType<typeof createApi>;

export function authorisedFetch(session: Session, base: typeof fetch = (...a) => fetch(...a)) {
  return async (input: Request): Promise<Response> => {
    const send = async (request: Request): Promise<Response> => {
      const token = session.token;
      if (token) request.headers.set("Authorization", `Bearer ${token}`);
      try {
        return await base(request);
      } catch {
        throw new ApiError(0, { title: "Network error" });
      }
    };
    const retry = input.clone(); // the body can only be read once
    const response = await send(input);
    if (response.status !== 401) return response;
    if (!(await session.refresh())) return response;
    return send(retry);
  };
}

export function createApi(session: Session, base?: typeof fetch) {
  // Same origin as the page (the dev server proxies /v1; production serves both together).
  const baseUrl = typeof window === "undefined" ? "" : window.location.origin;
  return createClient<paths>({ baseUrl, fetch: authorisedFetch(session, base) });
}

/** Return the data of an openapi-fetch result, or throw the problem as an ApiError. */
export async function ok<T>(
  result: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await result;
  if (!response.ok) {
    // openapi-fetch has already read the body and parsed it into `error`.
    const problem: Problem =
      error && typeof error === "object" ? (error as Problem) : { title: response.statusText || String(error ?? "") };
    throw new ApiError(response.status, problem);
  }
  return data as T;
}
