import { useState } from "react";

import { describeError } from "../api/problem";
import { useGlobalStop, useKillSwitch } from "../api/queries";
import { can } from "../auth/session";
import { useUser } from "../auth/SessionProvider";
import { Modal } from "./Overlay";
import { useToast } from "./Toast";

export const STOP_PHRASE = "STOP ALL AGENTS";

/** The emergency stop, in the top bar on every page (design §1.3, US-KILL-02). */
export function StopZone() {
  const user = useUser();
  const killSwitch = useKillSwitch();
  const [open, setOpen] = useState(false);
  const engaged = killSwitch.data?.global_engaged ?? false;
  const allowed = can.stopAll(user.role);
  return (
    <div className="stop-zone">
      <span className={`global-state${engaged ? " engaged" : ""}`} role="status">
        {killSwitch.isError ? "Stop state unknown" : engaged ? "All agents stopped" : "All agents running"}
      </span>
      {allowed &&
        (engaged ? (
          <button type="button" className="btn-danger-quiet" onClick={() => setOpen(true)}>
            Release stop
          </button>
        ) : (
          <button type="button" className="btn-danger" onClick={() => setOpen(true)}>
            Stop all agents
          </button>
        ))}
      {open && <StopModal engaged={engaged} onClose={() => setOpen(false)} />}
    </div>
  );
}

function StopModal({ engaged, onClose }: { engaged: boolean; onClose: () => void }) {
  const [reason, setReason] = useState("");
  const [phrase, setPhrase] = useState("");
  const stop = useGlobalStop();
  const toast = useToast();
  const reasonOk = reason.trim().length >= 3;
  const ready = reasonOk && (engaged || phrase === STOP_PHRASE) && !stop.isPending;

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    if (!ready) return;
    const input = engaged
      ? ({ engage: false, reason: reason.trim() } as const)
      : ({ engage: true, reason: reason.trim(), confirmation: STOP_PHRASE } as const);
    stop.mutate(input, {
      onSuccess: () => {
        toast(engaged ? "Released: agents can act again" : "Stopped all agents");
        onClose();
      },
    });
  };

  return (
    <Modal open danger title={engaged ? "Release the stop" : "Stop all agents"} onClose={onClose}>
      <form onSubmit={submit}>
        {engaged ? (
          <p>Agents can propose actions again. Suspended agents stay suspended. Approvals cancelled by the stop stay cancelled.</p>
        ) : (
          <p>
            Every agent is refused from now on, running gateway actions are cancelled where possible, and pending
            approvals are cancelled. This takes effect within seconds.
          </p>
        )}
        <div className="field">
          <label htmlFor="stop-reason">Reason (recorded in the audit log)</label>
          <textarea id="stop-reason" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={1000} />
        </div>
        {!engaged && (
          <div className="field">
            <label htmlFor="stop-phrase">
              Type <code>{STOP_PHRASE}</code> to confirm
            </label>
            <input id="stop-phrase" value={phrase} onChange={(e) => setPhrase(e.target.value)} autoComplete="off" />
          </div>
        )}
        {stop.error && (
          <p className="err" role="alert">
            {describeError(stop.error)}
          </p>
        )}
        <div className="actions-row">
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={engaged ? "btn-primary" : "btn-danger"} disabled={!ready}>
            {engaged ? "Release stop" : "Stop all agents"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
