import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { ApiError, api, beginAuthEpoch, setUnauthorizedHandler } from "../api/client.ts";
import type { Me } from "../api/types.ts";
import { AuthContext, type AuthContextValue, type AuthState } from "./context.ts";
import { isRole } from "./roles.ts";
import { clearVivaSessionStorage } from "./storage.ts";

export default function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ status: "loading" });
  // Only the latest /me request may set state (StrictMode double effects, retry clicks).
  const requestId = useRef(0);

  const refresh = useCallback(async (): Promise<Me | null> => {
    const id = ++requestId.current;
    // This /me is now the authority: 401s from requests sent before it are ignored.
    beginAuthEpoch();
    let next: AuthState;
    try {
      const user = await api.get<Me>("/me");
      next = isRole(user.role)
        ? { status: "authenticated", user }
        : {
            status: "unavailable",
            error: new ApiError(200, { detail: `Unknown role "${String(user.role)}".`, code: "bad_role" }),
          };
    } catch (err) {
      next = toFailureState(err);
    }
    // A newer refresh, sign-out or 401 superseded this one: report nothing, so a caller
    // (sign-in) never navigates on a user that isn't in state.
    if (id !== requestId.current) return null;
    // Signed out (no cookie, expired, deactivated): drop anything a previous user left in this tab.
    if (next.status === "anonymous") clearVivaSessionStorage();
    setState(next);
    return next.status === "authenticated" ? next.user : null;
  }, []);

  const signOut = useCallback(async () => {
    requestId.current++;
    try {
      await api.post<void>("/auth/logout");
    } catch {
      // Clear locally even if the server is unreachable; the cookie expires on its own.
    }
    clearVivaSessionStorage();
    setState({ status: "anonymous", signedOut: true });
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      requestId.current++;
      clearVivaSessionStorage();
      setState({ status: "anonymous" });
    });
    return () => setUnauthorizedHandler(null);
  }, []);

  const value = useMemo<AuthContextValue>(() => ({ ...state, refresh, signOut }), [state, refresh, signOut]);

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

function toFailureState(err: unknown): AuthState {
  if (err instanceof ApiError) {
    // 401: no or expired cookie, or a deactivated account (spec "Enforcement").
    if (err.status === 401) return { status: "anonymous" };
    return { status: "unavailable", error: err };
  }
  // Non-JSON body on a 200, or another unexpected failure.
  const detail = err instanceof Error ? err.message : "Unexpected response from the server.";
  return { status: "unavailable", error: new ApiError(0, { detail, code: "unexpected_response" }) };
}
