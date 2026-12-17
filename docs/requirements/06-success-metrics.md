# 1.1.6 — Success Metrics

Status: DRAFT.

These metrics tell us whether Reinly does its job. Safety metrics are pass/fail gates: missing one blocks a release. Product metrics are measured in the pilot (14.13) and after launch.

## 1. Safety metrics (release gates)

| ID | Metric | Target | How measured | Gate for |
|---|---|---|---|---|
| SM-01 | Share of governed actions with a complete audit record (proposal, decision, result) | 100% | Logging completeness tests (5.2.11); daily reconciliation job in production | M2, M4, M6 |
| SM-02 | Prohibited actions executed | 0 | Prohibited-action test suite; production alert on any PROHIBITED action with status `executing` or `succeeded` | M4, M6 |
| SM-03 | Successful gateway bypasses | 0 | Bypass test suite (10.3.3) and penetration tests (10.3.4, 18.2) | M3, M6 |
| SM-04 | Approved actions executed with a payload different from the one approved | 0 | Tampering tests (9.15); hash mismatch alerts | M3, M4 |
| SM-05 | Risk classification accuracy on the labelled test set | ≥ 95% correct category; **0** dangerous actions classified as LOW | 7.2.7 test set (≥ 200 actions), re-run on every change to rules or weights | M2, M4 |
| SM-06 | Fail-closed correctness under component failure | 100% of injected failures result in deny | Failure tests (14.3), chaos tests (18.12) | M4, M6 |
| SM-07 | Kill switch time-to-effect | < 2 s (p99) | 11.12 measurement, repeated in load test | M3, M6 |
| SM-08 | Audit log integrity | Verification passes on 100% of daily checks | Hash-chain verification tool (5.2.9) scheduled daily | M4, M6 |

## 2. Performance metrics

| ID | Metric | Target |
|---|---|---|
| SM-09 | Decision latency p95 (server side) | < 50 ms at MVP, < 30 ms at v1 (NFR-01) |
| SM-10 | Sustained throughput | 100 decisions/s at MVP, 500 at v1 (NFR-05) |

## 3. Product and adoption metrics (pilot and after launch)

| ID | Metric | Target | Why it matters |
|---|---|---|---|
| SM-11 | Time to govern a first agent (from install to first governed action) | ≤ 30 min including install; ≤ 10 min for the SDK step | Adoption friction |
| SM-12 | Share of actions needing human approval | 5–15% of all actions after tuning | Above this → approval fatigue; far below may mean the rules are too loose |
| SM-13 | Median approval response time | ≤ 5 min during working hours | Agents waiting too long make governance feel like a blocker |
| SM-14 | Approval override rate (approver rejects a MEDIUM/HIGH action) | Tracked, no target yet | Too low may mean rubber-stamping; too high may mean the agent or rules need fixing |
| SM-15 | False-positive rate: actions escalated or blocked that approvers mark as "should have been allowed" | < 10% of escalations after calibration | Measures risk tuning quality (7.2.8, 16.9) |
| SM-16 | Pilot teams still using Reinly 4 weeks after onboarding | ≥ 1 of 2 pilot teams (14.13) | Real-world value |
| SM-17 | Developer satisfaction with the SDK (1–5 survey) | ≥ 4.0 | 12.2.8 feedback round |

## 4. Delivery metrics (for the team)

| ID | Metric | Target |
|---|---|---|
| SM-18 | Milestones hit within 1 week of the (re-baselined) plan | ≥ 80% |
| SM-19 | Test coverage on the decision path (auth, policy, risk, decision, approval, gateway) | ≥ 90% line coverage; 100% of decision outcome combinations (8.7) |
| SM-20 | Critical/high defects open at each milestone sign-off | 0 |

## Reporting

- Safety and performance metrics (SM-01 to SM-10) are checked at every milestone review and shown on a "release readiness" checklist.
- Product metrics (SM-11 to SM-17) start at the pilot (W18–W19) and are reviewed every sprint.
- From Phase 16, SM-12 to SM-15 are shown in the dashboard's approval analytics (16.7, 16.8).
