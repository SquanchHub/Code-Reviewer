import type { ReactNode } from "react";
import { Link, NavLink, Outlet, useMatch } from "react-router-dom";

import type { Me, Role } from "../api/types.ts";
import { useAuth } from "../auth/context.ts";
import { homePathFor } from "../auth/roles.ts";
import Chip from "./Chip.tsx";

interface NavItem {
  to: string;
  label: string;
}

// Only screens a role can open go in its nav (spec "Roles and access control").
const NAV: Record<Role, NavItem[]> = {
  student: [
    { to: "/repos", label: "My repos" },
    { to: "/upload", label: "Upload & graph" },
  ],
  instructor: [{ to: "/instructor", label: "Class view" }],
  admin: [{ to: "/admin", label: "Admin console" }],
};

/** Header + main frame. Used by the signed-in layout and by the auth loading/error states. */
export function AppShell({ user, children }: { user?: Me; children: ReactNode }) {
  return (
    <>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <header className="site-header">
        <Link className="logo" to={user ? homePathFor(user.role) : "/"}>
          Viva
        </Link>
        {user && <SiteNav role={user.role} />}
        {user && <UserMenu user={user} />}
      </header>
      <main id="main" className="site-main">
        {children}
      </main>
    </>
  );
}

function SiteNav({ role }: { role: Role }) {
  // Graph, session and report screens are per repo, so they appear only while one is open.
  const onRepo = useMatch("/repos/:repoId");
  const onPractice = useMatch("/repos/:repoId/practice");
  const onSession = useMatch("/sessions/:sessionId");
  const onReport = useMatch("/repos/:repoId/report");
  const items = [...NAV[role]];
  if (role === "student" && onRepo) items.push({ to: onRepo.pathname, label: "Feature graph" });
  if (role === "student" && onPractice) items.push({ to: onPractice.pathname, label: "Mock review" });
  if (role === "student" && onSession) items.push({ to: onSession.pathname, label: "Mock review" });
  if (role === "student" && onReport) items.push({ to: onReport.pathname, label: "Readiness" });

  return (
    <nav className="site-nav" aria-label="Main">
      {items.map((item) => (
        <NavLink key={item.to} to={item.to} end className={({ isActive }) => (isActive ? "active" : undefined)}>
          {item.label}
        </NavLink>
      ))}
    </nav>
  );
}

function UserMenu({ user }: { user: Me }) {
  const { signOut } = useAuth();
  return (
    <div className="user-menu">
      <span className="user-name" title={user.username}>
        {user.display_name || user.username}
      </span>
      <Chip tone={user.role}>{user.role}</Chip>
      <button type="button" className="btn ghost small" onClick={() => void signOut()}>
        Sign out
      </button>
    </div>
  );
}

/** Layout route for every signed-in screen. Rendered inside <RequireAuth>, so a user exists. */
export default function AppLayout() {
  const auth = useAuth();
  if (auth.status !== "authenticated") return null;
  return (
    <AppShell user={auth.user}>
      <Outlet />
    </AppShell>
  );
}
