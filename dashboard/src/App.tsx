import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";

import { ApiError } from "./api/problem";
import { Session } from "./auth/session";
import { SessionProvider, useSession } from "./auth/SessionProvider";
import { Shell } from "./components/Shell";
import { ToastProvider } from "./components/Toast";
import { LiveProvider } from "./live/LiveProvider";
import { ActivityPage } from "./pages/Activity";
import { AgentDetailPage } from "./pages/AgentDetail";
import { AgentsPage } from "./pages/Agents";
import { AlertsPage } from "./pages/Alerts";
import { ApprovalsPage } from "./pages/Approvals";
import { AuditPage } from "./pages/Audit";
import { CostsPage, NotFoundPage } from "./pages/Costs";
import { InsightsPage } from "./pages/Insights";
import { LoginPage, SsoLandingPage } from "./pages/Login";
import { OverviewPage } from "./pages/Overview";
import { PoliciesPage } from "./pages/Policies";
import { PolicyEditorPage } from "./pages/PolicyEditor";
import { RiskPage } from "./pages/Risk";

export function makeQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 5_000,
        // Retry network blips, not answers: a 4xx won't change on retry.
        retry: (count, error) => !(error instanceof ApiError && error.status >= 400 && error.status < 500) && count < 2,
      },
      mutations: { retry: false }, // never repeat a vote or a stop automatically
    },
  });
}

function RequireAuth({ children }: { children: ReactNode }) {
  const { user } = useSession();
  const location = useLocation();
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  return <>{children}</>;
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/login/sso" element={<SsoLandingPage />} />
      <Route
        element={
          <RequireAuth>
            <LiveProvider>
              <Shell />
            </LiveProvider>
          </RequireAuth>
        }
      >
        <Route index element={<OverviewPage />} />
        <Route path="approvals" element={<ApprovalsPage />} />
        <Route path="approvals/:approvalId" element={<ApprovalsPage />} />
        <Route path="activity" element={<ActivityPage />} />
        <Route path="activity/:actionId" element={<ActivityPage />} />
        <Route path="agents" element={<AgentsPage />} />
        <Route path="agents/:agentId" element={<AgentDetailPage />} />
        <Route path="policies" element={<PoliciesPage />} />
        <Route path="policies/new" element={<PolicyEditorPage />} />
        <Route path="policies/:policyId" element={<PolicyEditorPage />} />
        <Route path="risk" element={<RiskPage />} />
        <Route path="audit" element={<AuditPage />} />
        <Route path="costs" element={<CostsPage />} />
        <Route path="insights" element={<InsightsPage />} />
        <Route path="alerts" element={<AlertsPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}

export function App() {
  const [session] = useState(() => new Session());
  const [queryClient] = useState(makeQueryClient);
  return (
    <SessionProvider session={session}>
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <BrowserRouter>
            <AppRoutes />
          </BrowserRouter>
        </ToastProvider>
      </QueryClientProvider>
    </SessionProvider>
  );
}
