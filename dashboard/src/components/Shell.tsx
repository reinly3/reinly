import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";

import { useApprovals } from "../api/queries";
import { can } from "../auth/session";
import { useSession, useUser } from "../auth/SessionProvider";
import { LiveIndicator } from "../live/LiveProvider";
import { alertPermission, askForAlerts, titleFor } from "../live/notify";
import { ErrorBoundary } from "./ErrorBoundary";
import { StopZone } from "./StopAll";

const ROLE_LABEL = { superadmin: "Super admin", approver: "Approver", auditor: "Auditor" } as const;

function Brand() {
  return (
    <span className="brand">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M4 4h10a6 6 0 0 1 0 12H9v4H4z" fill="none" stroke="currentColor" strokeWidth="2" />
        <path d="M12 16l5 4" stroke="currentColor" strokeWidth="2" />
      </svg>
      Reinly
    </span>
  );
}

export function Shell() {
  const user = useUser();
  const { session } = useSession();
  const pending = useApprovals("pending");
  const location = useLocation();
  const count = pending.data?.items.length ?? 0;
  const [alerts, setAlerts] = useState(alertPermission);
  useEffect(() => {
    document.title = titleFor(count);
  }, [count]);
  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="topbar">
        <Brand />
        <span className="hide-sm">
          <LiveIndicator />
        </span>
        <span className="spacer" />
        <span className="user-menu">
          <span className="hide-sm">
            {user.display_name} <span className="muted">({ROLE_LABEL[user.role]})</span>
          </span>
          {can.approve(user.role) && alerts === "default" && (
            <button type="button" className="hide-sm" onClick={() => void askForAlerts().then(setAlerts)}>
              Turn on desktop alerts
            </button>
          )}
          <button type="button" onClick={() => void session.logout()}>
            Sign out
          </button>
        </span>
        <StopZone />
      </header>
      <nav className="side" aria-label="Main">
        <NavLink to="/" end>
          Overview
        </NavLink>
        <NavLink to="/approvals">
          Pending approvals
          {count > 0 && (
            <span className="count" aria-label={`${count} waiting`}>
              {count >= 100 ? "99+" : count}
            </span>
          )}
        </NavLink>
        <NavLink to="/activity">Live activity</NavLink>
        <NavLink to="/agents">Agents</NavLink>
        <div className="group">Governance</div>
        <NavLink to="/policies">Policies and roles</NavLink>
        <NavLink to="/risk">Risk monitoring</NavLink>
        <NavLink to="/insights">Insights</NavLink>
        <NavLink to="/alerts">Alerts</NavLink>
        {can.readAudit(user.role) && <NavLink to="/audit">Audit log</NavLink>}
        <NavLink to="/costs">Costs</NavLink>
      </nav>
      <main id="main" tabIndex={-1}>
        <ErrorBoundary resetKey={location.pathname}>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
  );
}
