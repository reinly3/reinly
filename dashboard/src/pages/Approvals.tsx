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
                        <code>{a.type}</code>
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
      {a.flagged && !decided && (
        <div className="flag-banner" role="note">
          Flagged: high risk. Read the exact payload, then type the first 8 characters of its hash to approve.
        </div>
      )}
      {a.outside_agent_roles && (
        <div className="flag-banner" role="note">
          This action is outside the agent's roles. Approving it is an exception and is always flagged.
        </div>
      )}
      <dl className="kv">
        <dt>Agent</dt>
        <dd>{a.agent_name}</dd>
        <dt>Action</dt>
        <dd>
          <code>{a.type}</code> <span className="mono">{a.resource}</span>
        </dd>
        <dt>Risk</dt>
        <dd>
          <RiskBadge category={a.decision.category} score={a.decision.risk_score} />
        </dd>
        <dt>Action hash</dt>
        <dd className="mono" style={{ wordBreak: "break-all" }}>
          {a.action_hash}
        </dd>
        <dt>Status</dt>
        <dd>
          {decided ? a.status : `Waiting (${a.approvals_received ?? 0} of ${a.required_approvals ?? 1} approvals)`}
        </dd>
        <dt>Expires</dt>
        <dd>
          {formatDateTime(a.expires_at)} <span className="muted">({relative(a.expires_at)})</span>
        </dd>
      </dl>
      <PayloadBlock value={a.canonical_action} label="Exact payload (what will run)" />
      <UntrustedBox context={a.context as Record<string, unknown> | undefined} />
      <RiskExplanation explanation={a.risk_explanation} matched={a.decision.matched_rules} />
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
            Read it from the action hash above. This makes you look at what you are approving.
          </div>
        </div>
      )}
      {vote.error && (
        <p className="err" role="alert">
          {conflict ? "Someone else decided this first, or it expired. The list has been refreshed." : describeError(vote.error)}
        </p>
      )}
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
