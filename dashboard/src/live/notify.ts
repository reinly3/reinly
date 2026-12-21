/**
 * Browser notifications for new approval requests (13.5.4).
 *
 * Opt-in: the browser only asks after the user clicks "Turn on desktop alerts". A
 * notification says that something is waiting and how risky it is; it never carries the
 * payload (events don't have it, 09 §5). Clicking it opens the approval in the dashboard.
 */
import type { LiveEvent } from "./sse";

export type AlertPermission = NotificationPermission | "unsupported";

export function alertPermission(): AlertPermission {
  return typeof Notification === "undefined" ? "unsupported" : Notification.permission;
}

export async function askForAlerts(): Promise<AlertPermission> {
  if (typeof Notification === "undefined") return "unsupported";
  return Notification.requestPermission();
}

export function notificationFor(event: LiveEvent): { title: string; body: string; tag: string; url: string } | null {
  if (event.type !== "approval.requested") return null;
  const approvalId = typeof event.data.approval_id === "string" ? event.data.approval_id : null;
  if (!approvalId) return null;
  const category = typeof event.data.category === "string" ? event.data.category : "";
  const flagged = event.data.flagged === true;
  return {
    title: flagged ? "Flagged approval waiting" : "Approval waiting",
    body: `An agent is waiting for a decision${category ? ` (${category} risk)` : ""}.`,
    tag: approvalId, // the same approval never shows twice
    url: `/approvals/${approvalId}`,
  };
}

export function showApprovalAlert(event: LiveEvent, open: (url: string) => void): boolean {
  const note = notificationFor(event);
  if (!note || alertPermission() !== "granted") return false;
  if (typeof document !== "undefined" && document.visibilityState === "visible" && document.hasFocus()) return false;
  const n = new Notification(note.title, { body: note.body, tag: note.tag });
  n.onclick = () => {
    window.focus();
    open(note.url);
    n.close();
  };
  return true;
}

/** "(3) Reinly" in the tab title while approvals are waiting. */
export function titleFor(pending: number): string {
  return pending > 0 ? `(${pending > 99 ? "99+" : pending}) Reinly` : "Reinly";
}
