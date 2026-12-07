import { useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router-dom";

import { api, toApiError } from "../api/client.ts";
import type { Me } from "../api/types.ts";
import { useAuth, type LoginRedirectState } from "../auth/context.ts";
import { homePathFor } from "../auth/roles.ts";
import { AppShell } from "../components/AppLayout.tsx";
import Card from "../components/Card.tsx";

// Screen 1 (V-3). POST /auth/login sets the session cookie; refresh() then loads GET /me, and the
// signed-in render below sends the user back where they were headed, or to their role's home.

/**
 * Only same-app paths: never an absolute URL ("//evil.example"), no backslash ("/\evil.example"
 * reads as "//"), no control characters, and never back to /login.
 */
function safeFrom(state: unknown): string | null {
  const from = (state as LoginRedirectState | null)?.from;
  if (typeof from !== "string" || !from.startsWith("/")) return null;
  if (from[1] === "/" || /[\u0000-\u001f\u007f\\]/.test(from)) return null;
  if (from === "/login" || from.startsWith("/login?")) return null;
  return from;
}

export default function SignIn() {
  const auth = useAuth();
  const location = useLocation();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (auth.status === "authenticated") {
    // A guard re-checks the role, so `from` on another role's screen still lands on the right home.
    return <Navigate to={safeFrom(location.state) ?? homePathFor(auth.user.role)} replace />;
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api.post<Me>("/auth/login", { username: username.trim(), password });
      const me = await auth.refresh();
      // On success the render above redirects. null means the cookie didn't stick or /me failed.
      if (!me) setError("You're signed in, but Viva couldn't load your account. Try again.");
    } catch (err) {
      const e = toApiError(err);
      if (e.code === "invalid_credentials") {
        setError("Wrong username or password.");
        setPassword(""); // only a wrong password is cleared; a network or server error keeps it
      } else {
        setError(e.detail);
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <AppShell>
      <Card className="narrow sign-in">
        <h1 className="sign-in-title">Viva</h1>
        <p className="muted sign-in-lead">
          Own the code you vibe-coded. Practice your oral code review before the real one.
        </p>
        <form onSubmit={onSubmit}>
          <label className="field-label" htmlFor="username">
            Username
          </label>
          <input
            id="username"
            name="username"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            maxLength={64}
            required
            autoFocus
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          />
          <label className="field-label" htmlFor="password">
            Password
          </label>
          <input
            id="password"
            name="password"
            type="password"
            autoComplete="current-password"
            maxLength={1024}
            required
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
          {error && (
            <p className="field-error sign-in-error" role="alert">
              {error}
            </p>
          )}
          <button className="btn sign-in-submit" type="submit" disabled={busy || !username.trim() || !password}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
        </form>
        <p className="muted note">
          Accounts are created by your course admin. Students, instructors and admins each open
          their own home page after signing in.
        </p>
      </Card>
    </AppShell>
  );
}
