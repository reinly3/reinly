import { useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { ApiError, describeError } from "../api/problem";
import { useApproval, useApprovals, useVote, type Schemas } from "../api/queries";
import { Drawer } from "../components/Overlay";
import { PayloadBlock, UntrustedBox } from "../components/Payload";
import { RiskBadge } from "../components/RiskBadge";
import { RiskExplanation } from "../components/RiskExplanation";
import { QueryView } from "../components/States";
import { useToast } from "../components/Toast";
import { can } from "../auth/session";
import { describeAction, whyAsked, type Fact } from "../lib/describeAction";
import { ACTION_LABELS } from "../lib/resources";
import { useUser } from "../auth/SessionProvider";
import { formatDateTime, formatTime, relative } from "../lib/format";

export function ApprovalsPage() {
  const navigate = useNavigate();
  const { approvalId } = useParams();
  const approvals = useApprovals("pending");
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Pending approvals</h1>
          <p className="muted" style={{ margin: 0 }}>
            Each approval covers exactly one payload. If the agent changes anything, it needs a new approval.
          </p>
        </div>
      </div>
      <QueryView query={approvals} isEmpty={(d) => d.items.length === 0} empty="Nothing is waiting. New requests appear here as they arrive.">
        {(data) => (
          <div className="table-wrap" tabIndex={0}>
            <table>
              <thead>
                <tr>
                  <th>Requested</th>
                  <th>Agent</th>
                  <th>Action</th>
                  <th>Risk</th>
                  <th>Votes</th>
                  <th>Expires</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((a) => (
                  <tr key={a.approval_id} className="clickable" onClick={() => navigate(`/approvals/${a.approval_id}`)}>
                    <td className="mono">{formatTime(a.created_at)}</td>
                    <td>{a.agent_name}</td>
                    <td>
                      <a
                        href={`/approvals/${a.approval_id}`}
                        onClick={(e) => {
                          e.preventDefault();
                          e.stopPropagation();
                          navigate(`/approvals/${a.approval_id}`);
                        }}
                      >
                        {ACTION_LABELS[a.type] ?? a.type}
                      </a>{" "}
                      <span className="mono muted">{a.resource}</span>
                    </td>
                    <td>
                      <RiskBadge category={a.category} score={a.risk_score} />
                      {a.flagged && <span className="muted"> flagged</span>}
                    </td>
                    <td className="mono">
                      {a.approvals_received ?? 0}/{a.required_approvals ?? 1}
                    </td>
                    <td className="muted">{relative(a.expires_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </QueryView>
      {approvalId && <ApprovalDrawer approvalId={approvalId} onClose={() => navigate("/approvals")} />}
    </>
  );
}

function ApprovalDrawer({ approvalId, onClose }: { approvalId: string; onClose: () => void }) {
  const approval = useApproval(approvalId);
  return (
    <Drawer open title="Approval request" onClose={onClose}>
      <QueryView query={approval}>{(a) => <ApprovalDetail approval={a} onDone={onClose} />}</QueryView>
    </Drawer>
  );
}

export function ApprovalDetail({ approval: a, onDone }: { approval: Schemas["ApprovalDetail"]; onDone: () => void }) {
  const user = useUser();
  const decided = a.status !== "pending";
  return (
    <>
      <Request approval={a} />
      {a.votes.length > 0 && (
        <>
          <h3>Votes</h3>
          <ul className="timeline">
            {a.votes.map((v) => (
              <li key={`${v.user_id}-${v.decided_at}`}>
                <strong>{v.vote === "approve" ? "Approved" : "Rejected"}</strong> by <span className="mono">{v.user_id}</span>{" "}
                <span className="muted">{formatDateTime(v.decided_at)}</span>
                <div>{v.reason}</div>
              </li>
            ))}
          </ul>
        </>
      )}
      {a.flagged && !decided && (
        <div className="flag-banner" role="note">
          Flagged: high risk. To approve, open the technical details, read the exact payload and type the first 8 characters of its hash.
        </div>
      )}
      {a.outside_agent_roles && (
        <div className="flag-banner" role="note">
          This action is outside the agent's roles. Approving it is an exception and is always flagged.
        </div>
      )}
      {!decided && can.approve(user.role) && (
        a.you_can_decide ? (
          <VoteForm approval={a} onDone={onDone} />
        ) : (
          <p className="muted">You can't decide this one (you own the agent, or you have already voted).</p>
        )
      )}
    </>
  );
}

/** What the agent wants, in Reinly's words, then why a person is asked (13.5.5, ADR-0009). */
function Request({ approval: a }: { approval: Schemas["ApprovalDetail"] }) {
  const d = describeAction(a.canonical_action);
  const [open, setOpen] = useState(!d.complete);
  const reasons = whyAsked(a.decision.matched_rules, a.risk_explanation, a.outside_agent_roles);
  const pending = a.status === "pending";
  const { agent_reasoning: words, ...otherContext } = (a.context ?? {}) as Record<string, unknown>;
  return (
    <>
      <p className="ask">
        <strong>{a.agent_name}</strong> wants to {d.sentence}
      </p>
      <p className="ask-meta">
        <RiskBadge category={a.decision.category} />
        <span>
          {pending
            ? `Expires ${relative(a.expires_at)}. If nobody decides by then, it doesn't run.`
            : `Status: ${a.status}`}
        </span>
        {pending && (a.required_approvals ?? 1) > 1 && (
          <span>
            {a.approvals_received ?? 0} of {a.required_approvals} people have approved.
          </span>
        )}
      </p>
      {d.warnings.length > 0 && (
        <ul className="flag-banner warnings" aria-label="Warnings">
          {d.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      )}
      <Facts items={[...d.facts, { label: "Can it be undone?", value: d.undo }]} />
      {d.data.length > 0 && (
        <section className="sent" aria-label={d.dataTitle}>
          <h3>{d.dataTitle}</h3>
          <p className="muted">The names on the left were chosen by the agent.</p>
          <Facts items={d.data} mono />
        </section>
      )}
      <h3>Why you are being asked</h3>
      <ul className="reasons">
        {reasons.map((r) => (
          <li key={r}>{r}</li>
        ))}
      </ul>
      <UntrustedBox context={typeof words === "string" ? { agent_reasoning: words } : null} note="Reinly hasn't checked this. Decide from the facts above." />
      <button type="button" className="tech-toggle" aria-expanded={open} aria-controls="tech-details" onClick={() => setOpen(!open)}>
        {open ? "Hide technical details" : "Show technical details"}
      </button>{" "}
      <span className="muted">Exact payload, hash and score</span>
      <div id="tech-details" hidden={!open}>
        {open && (
          <>
            <PayloadBlock value={a.canonical_action} label="Exact payload (what will run)" />
            <dl className="kv">
              <dt>Action hash</dt>
              <dd className="mono" style={{ wordBreak: "break-all" }}>
                {a.action_hash}
              </dd>
              <dt>Type and target</dt>
              <dd>
                <code>{a.type}</code> <span className="mono">{a.resource}</span>
              </dd>
              <dt>Risk score</dt>
              <dd>{a.decision.risk_score} of 100</dd>
              <dt>Expires</dt>
              <dd>{formatDateTime(a.expires_at)}</dd>
            </dl>
            {Object.keys(otherContext).length > 0 && <PayloadBlock value={otherContext} label="Also sent by the agent (untrusted, not part of what runs)" />}
            <RiskExplanation explanation={a.risk_explanation} matched={a.decision.matched_rules} />
          </>
        )}
      </div>
    </>
  );
}

function Facts({ items, mono = false }: { items: Fact[]; mono?: boolean }) {
  return (
    <dl className="kv facts">
      {items.map((f, i) => (
        <div key={i}>
          <dt className={mono ? "mono" : undefined}>{f.label}</dt>
          <dd>{f.block ? <pre className="payload" tabIndex={0}>{f.value}</pre> : f.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The server's rule (approvals/service.py confirmation_phrase): 8 hex chars after "sha256:". */
export function confirmationFor(actionHash: string): string {
  return actionHash.replace(/^sha256:/, "").slice(0, 8).toLowerCase();
}

/** Reason is always required; flagged approvals also need the typed hash prefix (T-09). */
export function VoteForm({ approval, onDone }: { approval: Schemas["ApprovalDetail"]; onDone: () => void }) {
  const vote = useVote(approval.approval_id);
  const toast = useToast();
  const [reason, setReason] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const expected = confirmationFor(approval.action_hash);
  const reasonOk = reason.trim().length >= 3;
  const confirmOk = !approval.flagged || confirmation.trim().toLowerCase() === expected.toLowerCase();

  const send = (kind: "approve" | "reject") => {
    vote.mutate(
      {
        vote: kind,
        reason: reason.trim(),
        confirmation: kind === "approve" && approval.flagged ? confirmation.trim().toLowerCase() : undefined,
      },
      {
        onSuccess: () => {
          toast(kind === "approve" ? "Approved" : "Rejected");
          onDone();
        },
      },
    );
  };

  const conflict = vote.error instanceof ApiError && vote.error.status === 409;
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (reasonOk && confirmOk) send("approve");
      }}
      style={{ marginTop: "var(--space-4)" }}
    >
      <h3>Your decision</h3>
      <div className="field">
        <label htmlFor="vote-reason">Reason (required, recorded in the audit log)</label>
        <textarea id="vote-reason" rows={2} value={reason} maxLength={2000} onChange={(e) => setReason(e.target.value)} />
      </div>
      {approval.flagged && (
        <div className="field">
          <label htmlFor="vote-confirm">
            Type the first 8 characters of the action hash (after <code>sha256:</code>) to approve
          </label>
          <input
            id="vote-confirm"
            className="mono"
            value={confirmation}
            maxLength={64}
            autoComplete="off"
            spellCheck={false}
            onChange={(e) => setConfirmation(e.target.value)}
            aria-describedby="vote-confirm-hint"
          />
          <div className="hint" id="vote-confirm-hint">
            It is in the technical details, under the exact payload. This makes you look at what you are approving.
          </div>
        </div>
      )}
      {vote.error && (
        <p className="err" role="alert">
          {conflict ? "Someone else decided this first, or it expired. The list has been refreshed." : describeError(vote.error)}
        </p>
      )}
      <p className="muted">Approve: this may run once, exactly as shown. Reject: nothing runs, and the agent sees your reason.</p>
      <div className="actions-row">
        <button type="button" className="btn-danger-quiet" disabled={!reasonOk || vote.isPending} onClick={() => send("reject")}>
          Reject
        </button>
        <button type="submit" className="btn-primary" disabled={!reasonOk || !confirmOk || vote.isPending}>
          Approve this action
        </button>
      </div>
    </form>
  );
}
