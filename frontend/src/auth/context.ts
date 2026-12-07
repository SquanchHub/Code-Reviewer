import { createContext, useContext } from "react";

import type { ApiError } from "../api/client.ts";
import type { Me } from "../api/types.ts";

export type AuthState =
  | { status: "loading" }
  | { status: "authenticated"; user: Me }
  // signedOut: the user pressed Sign out, so the guards don't remember the page for the next login
  // (a shared lab computer would otherwise send the next person to this user's screen).
  | { status: "anonymous"; signedOut?: boolean }
  // GET /me failed for a reason other than "not signed in" (backend down, endpoint missing, bad shape).
  | { status: "unavailable"; error: ApiError };

export type AuthContextValue = AuthState & {
  /**
   * Re-fetch GET /me. Sign-in must call this after POST /auth/login succeeds, then navigate to
   * `from` (LoginRedirectState) or homePathFor(user.role). Resolves to null unless the user is now
   * in state; the guards send anyone else back to /login.
   */
  refresh: () => Promise<Me | null>;
  signOut: () => Promise<void>;
};

/** Router state passed to /login so sign-in can return the user where they were. */
export interface LoginRedirectState {
  from?: string;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}
