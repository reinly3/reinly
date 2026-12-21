/** React Query hooks over the typed client. Keys match LiveProvider.queriesFor. */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { useSession } from "../auth/SessionProvider";
import { ok } from "./client";
import type { components } from "./schema";

export type Schemas = components["schemas"];
export type ActionStatus = Schemas["ActionStatusValue"];
export type Category = Schemas["Category"];

export interface ActionFilters {
  agent_id?: string;
  status?: ActionStatus[];
  category?: Category[];
  q?: string;
}

const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;

export function useOverview() {
  const { api } = useSession();
  return useQuery({
    queryKey: ["overview"],
    queryFn: () => ok(api.GET("/v1/metrics/overview", { params: { query: { tz: timeZone } } })),
    refetchInterval: 30_000, // a fallback if the live feed is down
  });
}

export function useActions(filters: ActionFilters, limit = 50) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["actions", filters, limit],
    queryFn: () =>
      ok(
        api.GET("/v1/actions", {
          params: {
            query: {
              limit,
              agent_id: filters.agent_id || undefined,
              status: filters.status?.length ? filters.status : undefined,
              category: filters.category?.length ? filters.category : undefined,
              q: filters.q?.trim() || undefined,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  });
}

export type ActionDetail = Schemas["ActionDetail"];

/** GET /v1/actions/{id} answers agents with a status view and admins with the full detail. */
export async function fetchActionDetail(api: ReturnType<typeof useSession>["api"], actionId: string): Promise<ActionDetail> {
  const data = await ok(api.GET("/v1/actions/{action_id}", { params: { path: { action_id: actionId } } }));
  if (!data || typeof data !== "object" || !("canonical_action" in data)) {
    throw new Error("The server returned the agent view of this action, not the admin detail.");
  }
  return data as ActionDetail;
}

export function useAction(actionId: string | undefined) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["action", actionId],
    enabled: Boolean(actionId),
    queryFn: () => fetchActionDetail(api, actionId ?? ""),
  });
}

export function useApprovals(status: Schemas["ApprovalListItem"]["status"] = "pending") {
  const { api } = useSession();
  return useQuery({
    queryKey: ["approvals", status],
    queryFn: () => ok(api.GET("/v1/approvals", { params: { query: { status, limit: 100 } } })),
  });
}

export function useApproval(approvalId: string | undefined) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["approval", approvalId],
    enabled: Boolean(approvalId),
    queryFn: () =>
      ok(api.GET("/v1/approvals/{approval_id}", { params: { path: { approval_id: approvalId ?? "" } } })),
  });
}

export function useVote(approvalId: string) {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ vote, reason, confirmation }: { vote: "approve" | "reject"; reason: string; confirmation?: string }) => {
      const params = { path: { approval_id: approvalId } };
      const body = confirmation ? { reason, confirmation } : { reason };
      return vote === "approve"
        ? ok(api.POST("/v1/approvals/{approval_id}/approve", { params, body }))
        : ok(api.POST("/v1/approvals/{approval_id}/reject", { params, body: { reason } }));
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["approvals"] });
      void client.invalidateQueries({ queryKey: ["approval", approvalId] });
      void client.invalidateQueries({ queryKey: ["overview"] });
    },
  });
}

export function useAgents() {
  const { api } = useSession();
  return useQuery({
    queryKey: ["agents"],
    queryFn: () => ok(api.GET("/v1/agents", { params: { query: { limit: 200 } } })),
  });
}

export function useAgent(agentId: string | undefined) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["agent", agentId],
    enabled: Boolean(agentId),
    queryFn: () => ok(api.GET("/v1/agents/{agent_id}", { params: { path: { agent_id: agentId ?? "" } } })),
  });
}

export function useRegisterAgent() {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["AgentCreate"]) => ok(api.POST("/v1/agents", { body })),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["agents"] }),
  });
}

export function useAgentSwitch(agentId: string) {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ action, reason }: { action: "suspend" | "resume"; reason: string }) => {
      const params = { path: { agent_id: agentId } };
      return action === "suspend"
        ? ok(api.POST("/v1/agents/{agent_id}/suspend", { params, body: { reason } }))
        : ok(api.POST("/v1/agents/{agent_id}/resume", { params, body: { reason } }));
    },
    onSettled: () => {
      for (const key of [["agents"], ["agent", agentId], ["killswitch"], ["overview"]]) {
        void client.invalidateQueries({ queryKey: key });
      }
    },
  });
}

export function useKillSwitch() {
  const { api } = useSession();
  return useQuery({
    queryKey: ["killswitch"],
    queryFn: () => ok(api.GET("/v1/kill-switch")),
    refetchInterval: 15_000,
  });
}

export function useGlobalStop() {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (input: { engage: true; reason: string; confirmation: "STOP ALL AGENTS" } | { engage: false; reason: string }) =>
      input.engage
        ? ok(api.POST("/v1/kill-switch/global/engage", { body: { reason: input.reason, confirmation: input.confirmation } }))
        : ok(api.POST("/v1/kill-switch/global/release", { body: { reason: input.reason } })),
    onSettled: () => void client.invalidateQueries(),
  });
}

export function usePolicies() {
  const { api } = useSession();
  return useQuery({ queryKey: ["policies"], queryFn: () => ok(api.GET("/v1/policies")) });
}

export function useAudit(filters: { event_type?: string; subject_id?: string }, enabled: boolean) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["audit", filters],
    enabled,
    queryFn: () =>
      ok(
        api.GET("/v1/audit", {
          params: {
            query: {
              limit: 100,
              event_type: filters.event_type || undefined,
              subject_id: filters.subject_id?.trim() || undefined,
            },
          },
        }),
      ),
    placeholderData: keepPreviousData,
  });
}

// ------------------------------------------------------------------ Phase 13 part 2

export function usePolicy(policyId: string | undefined) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["policies", policyId],
    enabled: Boolean(policyId),
    queryFn: () => ok(api.GET("/v1/policies/{policy_id}", { params: { path: { policy_id: policyId ?? "" } } })),
  });
}

export function usePolicyVersions(policyId: string | undefined) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["policies", policyId, "versions"],
    enabled: Boolean(policyId),
    queryFn: () =>
      ok(api.GET("/v1/policies/{policy_id}/versions", { params: { path: { policy_id: policyId ?? "" } } })),
  });
}

export function useValidatePolicy() {
  const { api } = useSession();
  return useMutation({
    mutationFn: (source_yaml: string) => ok(api.POST("/v1/policies/validate", { body: { source_yaml } })),
  });
}

export function useSavePolicy(policyId: string | undefined) {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ source_yaml, change_note, version }: { source_yaml: string; change_note: string; version?: number }) =>
      policyId
        ? ok(
            api.PUT("/v1/policies/{policy_id}", {
              params: { path: { policy_id: policyId }, header: { "If-Match": `"${version ?? ""}"` } },
              body: { source_yaml, change_note },
            }),
          )
        : ok(api.POST("/v1/policies", { body: { source_yaml, change_note } })),
    onSettled: () => void client.invalidateQueries({ queryKey: ["policies"] }),
  });
}

export function useRollbackPolicy(policyId: string) {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { to_version: number; change_note: string }) =>
      ok(api.POST("/v1/policies/{policy_id}/rollback", { params: { path: { policy_id: policyId } }, body })),
    onSettled: () => void client.invalidateQueries({ queryKey: ["policies"] }),
  });
}

export function useSimulate() {
  const { api } = useSession();
  return useMutation({
    mutationFn: (body: Schemas["SimulateRequest"]) => ok(api.POST("/v1/policies/simulate", { body })),
  });
}

export function useSetRoles(agentId: string) {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (roles: string[]) =>
      ok(api.PUT("/v1/agents/{agent_id}/roles", { params: { path: { agent_id: agentId } }, body: { roles } })),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["agents"] });
      void client.invalidateQueries({ queryKey: ["agent", agentId] });
    },
  });
}

export function useAgentKeys(agentId: string, enabled: boolean) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["agent", agentId, "keys"],
    enabled,
    queryFn: () => ok(api.GET("/v1/agents/{agent_id}/keys", { params: { path: { agent_id: agentId } } })),
  });
}

// ------------------------------------------------------------------ Phase 15: costs

export interface CostRange {
  from: string; // YYYY-MM-DD, inclusive
  to: string;
}

export function useCostSummary(range: CostRange) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["costs", "summary", range, timeZone],
    queryFn: () =>
      ok(api.GET("/v1/costs/summary", { params: { query: { from: range.from, to: range.to, tz: timeZone } } })),
    placeholderData: keepPreviousData,
  });
}

export function usePricing() {
  const { api } = useSession();
  return useQuery({ queryKey: ["costs", "pricing"], queryFn: () => ok(api.GET("/v1/costs/pricing")) });
}

export function useAddPrice() {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { provider: string; model: string; input_per_mtok: string; output_per_mtok: string; change_note?: string }) =>
      ok(api.POST("/v1/costs/pricing", { body })),
    onSettled: () => void client.invalidateQueries({ queryKey: ["costs"] }),
  });
}

export function useStarterPrices() {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => ok(api.POST("/v1/costs/pricing/starter")),
    onSettled: () => void client.invalidateQueries({ queryKey: ["costs"] }),
  });
}

export function useAgentBudget(agentId: string) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["agent", agentId, "budget"],
    queryFn: async () => {
      const result = await api.GET("/v1/agents/{agent_id}/budget", { params: { path: { agent_id: agentId } } });
      if (result.response.status === 404) return null; // no budget set
      return ok(Promise.resolve(result));
    },
  });
}

export function useSetBudget(agentId: string) {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { daily_usd: string | null; monthly_usd: string | null; alert_percent: number; auto_suspend: boolean }) =>
      ok(api.PUT("/v1/agents/{agent_id}/budget", { params: { path: { agent_id: agentId } }, body })),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["agent", agentId] });
      void client.invalidateQueries({ queryKey: ["agents"] });
    },
  });
}

export function useDeleteBudget(agentId: string) {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => ok(api.DELETE("/v1/agents/{agent_id}/budget", { params: { path: { agent_id: agentId } } })),
    onSettled: () => void client.invalidateQueries({ queryKey: ["agent", agentId] }),
  });
}

/** Live activity with "Load more" (16.11): pages of 50 via the list cursor. */
export function useActionPages(filters: ActionFilters, pageSize = 50) {
  const { api } = useSession();
  return useInfiniteQuery({
    queryKey: ["actions", "pages", filters, pageSize],
    initialPageParam: undefined as string | undefined,
    queryFn: ({ pageParam }) =>
      ok(
        api.GET("/v1/actions", {
          params: {
            query: {
              limit: pageSize,
              cursor: pageParam,
              agent_id: filters.agent_id || undefined,
              status: filters.status?.length ? filters.status : undefined,
              category: filters.category?.length ? filters.category : undefined,
              q: filters.q?.trim() || undefined,
            },
          },
        }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
}

// ------------------------------------------------------------------ analytics (Phase 16)

export interface DayRange {
  from: string;
  to: string;
}

export function useRiskDistribution(range: DayRange) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["analytics", "risk", range],
    queryFn: () => ok(api.GET("/v1/analytics/risk", { params: { query: range } })),
    placeholderData: keepPreviousData,
  });
}

export function useTopRisks(range: DayRange) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["analytics", "top", range],
    queryFn: () => ok(api.GET("/v1/analytics/top-risks", { params: { query: { ...range, limit: 10 } } })),
    placeholderData: keepPreviousData,
  });
}

export function useBlockedSummary(range: DayRange) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["analytics", "blocked", range],
    queryFn: () => ok(api.GET("/v1/analytics/blocked", { params: { query: range } })),
    placeholderData: keepPreviousData,
  });
}

export function useAnomalies() {
  const { api } = useSession();
  return useQuery({
    queryKey: ["analytics", "anomalies"],
    queryFn: () => ok(api.GET("/v1/analytics/anomalies")),
    refetchInterval: 60_000,
  });
}

export function useApprovalStats(range: DayRange) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["analytics", "approvals", range],
    queryFn: () => ok(api.GET("/v1/analytics/approvals", { params: { query: range } })),
    placeholderData: keepPreviousData,
  });
}

export function usePolicyEffectiveness(range: DayRange) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["analytics", "policies", range],
    queryFn: () => ok(api.GET("/v1/analytics/policies", { params: { query: range } })),
    placeholderData: keepPreviousData,
  });
}

export function useRiskTuning(range: DayRange) {
  const { api } = useSession();
  return useQuery({
    queryKey: ["analytics", "tuning", range],
    queryFn: () => ok(api.GET("/v1/analytics/risk-tuning", { params: { query: range } })),
    placeholderData: keepPreviousData,
  });
}

export type AlertRule = Schemas["AlertRule"];
export type AlertRuleCreate = Schemas["AlertRuleCreate"];

export function useAlertRules() {
  const { api } = useSession();
  return useQuery({ queryKey: ["alerts", "rules"], queryFn: () => ok(api.GET("/v1/alert-rules")) });
}

export function useAlertEvents() {
  const { api } = useSession();
  return useQuery({
    queryKey: ["alerts", "events"],
    queryFn: () => ok(api.GET("/v1/alert-events", { params: { query: { limit: 50 } } })),
  });
}

export function useCreateAlertRule() {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: AlertRuleCreate) => ok(api.POST("/v1/alert-rules", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["alerts"] }),
  });
}

export function useUpdateAlertRule() {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...body }: { id: string } & Schemas["AlertRuleUpdate"]) =>
      ok(api.PATCH("/v1/alert-rules/{rule_id}", { params: { path: { rule_id: id } }, body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["alerts"] }),
  });
}

export function useDeleteAlertRule() {
  const { api } = useSession();
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => ok(api.DELETE("/v1/alert-rules/{rule_id}", { params: { path: { rule_id: id } } })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["alerts"] }),
  });
}
