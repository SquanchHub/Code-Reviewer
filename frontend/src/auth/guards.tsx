import { Link, Navigate, Outlet, useLocation } from "react-router-dom";

import type { Role } from "../api/types.ts";
import { AppShell } from "../components/AppLayout.tsx";
import Card from "../components/Card.tsx";
import { useAuth, type AuthContextValue, type LoginRedirectState } from "./context.ts";
import { homePathFor } from "./roles.ts";

/** Signed-in routes. Anonymous users go to /login, remembering where they were headed. */
export function RequireAuth() {
  const auth = useAuth();
  const location = useLocation();

  if (auth.status === "anonymous") {
    // After an expired session, come back here; after Sign out, the next login starts at home.
    if (auth.signedOut) return <Navigate to="/login" replace />;
    const state: LoginRedirectState = { from: location.pathname + location.search };
    return <Navigate to="/login" replace state={state} />;
  }
  if (auth.status !== "authenticated") return <AuthPending auth={auth} />;
  return <Outlet />;
}

/** Role-scoped routes. A user on another role's screen is sent to their own home. */
export function RequireRole({ role }: { role: Role }) {
  const auth = useAuth();
  if (auth.status !== "authenticated") return null; // RequireAuth sits above this.
  if (auth.user.role !== role) return <Navigate to={homePathFor(auth.user.role)} replace />;
  return <Outlet />;
}

/** `/` and unknown paths: the user's home when signed in, otherwise /login. */
export function HomeRedirect() {
  const auth = useAuth();
  if (auth.status === "authenticated") return <Navigate to={homePathFor(auth.user.role)} replace />;
  if (auth.status === "anonymous") return <Navigate to="/login" replace />;
  return <AuthPending auth={auth} />;
}

function AuthPending({ auth }: { auth: AuthContextValue }) {
  if (auth.status === "loading") {
    return (
      <AppShell>
        <p className="muted" role="status">
          Loading your account…
        </p>
      </AppShell>
    );
  }
  if (auth.status !== "unavailable") return null;

  // Backend down, /api/me not deployed yet, or an unexpected response. Don't bounce to /login:
  // the user may well be signed in, and a redirect would hide the real problem.
  return (
    <AppShell>
      <Card className="narrow" role="alert" title="Viva can't load your account right now">
        <p className="muted">
          The server didn't answer the account check. Try again in a moment.
        </p>
        <p className="muted error-detail">
          {auth.error.detail} <code>({auth.error.code})</code>
        </p>
        <div className="button-row">
          <button type="button" className="btn" onClick={() => void auth.refresh()}>
            Try again
          </button>
          <Link className="btn ghost" to="/login">
            Go to sign in
          </Link>
        </div>
      </Card>
    </AppShell>
  );
}
