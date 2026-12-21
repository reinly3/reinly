import { createContext, useContext, useMemo, useSyncExternalStore, type ReactNode } from "react";

import { createApi, type Api } from "../api/client";
import { Session, type SessionState, type User } from "./session";

interface SessionContextValue {
  session: Session;
  api: Api;
  user: User | null;
  endedReason: string | null;
}

const SessionContext = createContext<SessionContextValue | null>(null);

export function SessionProvider({ session, children }: { session: Session; children: ReactNode }) {
  const state: SessionState = useSyncExternalStore(
    (listener) => session.subscribe(listener),
    () => session.snapshot,
  );
  const api = useMemo(() => createApi(session), [session]);
  const value = useMemo(
    () => ({ session, api, user: state.user, endedReason: state.endedReason }),
    [session, api, state],
  );
  return <SessionContext.Provider value={value}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error("useSession outside SessionProvider");
  return value;
}

/** The signed-in user; only for components rendered inside the authenticated shell. */
export function useUser(): User {
  const { user } = useSession();
  if (!user) throw new Error("useUser without a signed-in user");
  return user;
}
