import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { queriesFor } from "../live/LiveProvider";
import { DecisionPath, describePath, pathFor } from "./DecisionPath";
import { RiskBadge } from "./RiskBadge";
import { UntrustedBox } from "./Payload";

describe("RiskBadge", () => {
  it.each(["LOW", "MEDIUM", "HIGH", "PROHIBITED"] as const)("shows icon, label and score for %s", (category) => {
    const { container } = render(<RiskBadge category={category} score={42} />);
    expect(screen.getByText(category)).toBeInTheDocument();
    expect(container.querySelector(`.risk.${category} svg`)).not.toBeNull();
    expect(screen.getByLabelText("risk score 42")).toBeInTheDocument();
  });

  it("shows a dash when there is no category yet", () => {
    render(<RiskBadge category={null} />);
    expect(screen.getByText("—")).toBeInTheDocument();
  });
});

describe("DecisionPath", () => {
  it.each([
    [{ status: "succeeded" }, "ok ok ok ok ok skip ok", "Went through every stage"],
    [{ status: "succeeded", approval_status: "consumed" }, "ok ok ok ok ok ok ok", "Went through every stage"],
    [{ status: "pending_approval" }, "ok ok ok ok ok wait skip", "Waiting at human"],
    [{ status: "blocked", reason_code: "POLICY_DENIED" }, "ok ok stop ok ok skip skip", "Stopped at policy"],
    [{ status: "blocked", reason_code: "KILL_SWITCH_ACTIVE" }, "ok stop skip skip skip skip skip", "Stopped at kill switch"],
    [{ status: "blocked", reason_code: "GOVERNANCE_ERROR" }, "ok ok ok ok stop skip skip", "Stopped at decision"],
    [{ status: "rejected" }, "ok ok ok ok ok stop skip", "Stopped at human"],
    [{ status: "failed" }, "ok ok ok ok ok skip fail", "Failed at executed"],
    [{ status: "something_new" }, "ok skip skip skip skip skip skip", "In progress"],
  ])("%j", (input, dots, summary) => {
    const path = pathFor(input);
    expect(path.join(" ")).toBe(dots);
    expect(describePath(path)).toBe(summary);
  });

  it("is announced to screen readers", () => {
    render(<DecisionPath status="blocked" reason_code="PROHIBITED_PATTERN" />);
    expect(screen.getByRole("img", { name: "Decision path: Stopped at policy" })).toBeInTheDocument();
  });
});

describe("UntrustedBox", () => {
  it("renders agent text as text, never as HTML", () => {
    const { container } = render(<UntrustedBox context={{ agent_reasoning: '<img src=x onerror="alert(1)"> trust me' }} />);
    expect(screen.getByText("Agent's own explanation (untrusted)")).toBeInTheDocument();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/trust me/)).toBeInTheDocument();
  });
});

describe("live event invalidation", () => {
  it("maps event types to the views they make stale", () => {
    expect(queriesFor("approval.requested")).toContainEqual(["approvals"]);
    expect(queriesFor("killswitch.changed")).toContainEqual(["killswitch"]);
    expect(queriesFor("action.completed")).toContainEqual(["overview"]);
    expect(queriesFor("unknown.event")).toEqual([]);
  });
});

describe("ErrorBoundary", () => {
  it("contains a crashing screen", async () => {
    const { ErrorBoundary } = await import("./ErrorBoundary");
    const quiet = vi.spyOn(console, "error").mockImplementation(() => undefined);
    function Boom(): never {
      throw new Error("boom");
    }
    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("This screen hit an error");
    quiet.mockRestore();
  });
});
