import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";

import { useNavigate } from "react-router-dom";

import { can } from "../auth/session";
import { useSession } from "../auth/SessionProvider";
import { showApprovalAlert } from "./notify";
import { LiveFeed, type LiveEvent, type LiveStatus } from "./sse";

interface LiveContextValue {
  status: LiveStatus;
  /** Most recent events first (IDs and outcomes only, 09 §5). */
  recent: LiveEvent[];
}

const LiveContext = createContext<LiveContextValue>({ status: "stopped", recent: [] });
const RECENT_LIMIT = 200;

/** Which cached queries an event makes stale. */
export function queriesFor(type: string): string[][] {
  if (type.startsWith("action.")) return [["actions"], ["action"], ["overview"]];
  if (type.startsWith("approval.")) return [["approvals"], ["approval"], ["overview"], ["action"]];
  if (type.startsWith("agent.")) return [["agents"], ["agent"], ["overview"]];
  if (type.startsWith("killswitch.")) return [["killswitch"], ["agents"], ["agent"], ["overview"]];
  if (type.startsWith("policy.")) return [["policies"]];
  if (type.startsWith("budget.")) return [["costs"], ["agent"], ["agents"], ["overview"]];
  if (type === "alert.fired") return [["alerts"]];
  if (type === "metrics.tick") return [["overview"]];
  return [];
}

export function LiveProvider({ children }: { children: ReactNode }) {
  const { session, user } = useSession();
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<LiveStatus>("stopped");
  const [recent, setRecent] = useState<LiveEvent[]>([]);
  const pending = useRef(new Set<string>());
  const flushTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const signedIn = user !== null;
  const mayApprove = user !== null && can.approve(user.role);
  const navigate = useNavigate();

  useEffect(() => {
    if (!signedIn) return;
    // Batch invalidations: a burst of events refetches each view once.
    const invalidate = (keys: string[][]) => {
      for (const key of keys) pending.current.add(JSON.stringify(key));
      if (flushTimer.current) return;
      flushTimer.current = setTimeout(() => {
        flushTimer.current = null;
        const batch = [...pending.current];
        pending.current.clear();
        for (const key of batch) {
          void queryClient.invalidateQueries({ queryKey: JSON.parse(key) as string[] });
        }
      }, 250);
    };
    const feed = new LiveFeed({
      session,
      onStatus: setStatus,
      onEvent: (event) => {
        setRecent((list) => [event, ...list].slice(0, RECENT_LIMIT));
        invalidate(queriesFor(event.type));
        if (mayApprove) showApprovalAlert(event, navigate);
      },
      onResync: () => void queryClient.invalidateQueries(),
    });
    void feed.run();
    return () => {
      feed.stop();
      if (flushTimer.current) clearTimeout(flushTimer.current);
      flushTimer.current = null;
    };
  }, [session, signedIn, mayApprove, navigate, queryClient]);

  return <LiveContext.Provider value={{ status, recent }}>{children}</LiveContext.Provider>;
}

export function useLive(): LiveContextValue {
  return useContext(LiveContext);
}

export function LiveIndicator() {
  const { status } = useLive();
  const label = {
    open: "Live",
    connecting: "Connecting…",
    retrying: "Reconnecting…",
    stopped: "Not live",
  }[status];
  return (
    <span className={`live ${status}`} role="status" aria-live="polite">
      <i aria-hidden="true" />
      {label}
    </span>
  );
}
