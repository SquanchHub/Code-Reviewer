// Shared fetch client. Every call goes to same-origin /api with the session cookie.
// Errors are normalised to the backend's {detail, code} shape (workplan §4.4).

export interface ApiErrorBody {
  detail: string;
  code: string;
}

export class ApiError extends Error implements ApiErrorBody {
  readonly status: number;
  readonly detail: string;
  readonly code: string;

  constructor(status: number, body: ApiErrorBody) {
    super(body.detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = body.detail;
    this.code = body.code;
  }
}

const API_BASE = "/api";

// Called on any 401 outside /auth/* (a wrong password on /auth/login is not a lost session).
// AuthProvider registers this to drop the user, which sends the router to /login.
let onUnauthorized: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorized = handler;
}

// Bumped by AuthProvider at the start of every GET /me check. A 401 from a request sent before
// that (e.g. the first /me, still in flight when sign-in completes) must not sign the new session out.
let authEpoch = 0;

export function beginAuthEpoch(): void {
  authEpoch++;
}

type JsonBody = Record<string, unknown> | unknown[];

export interface RequestOptions extends Omit<RequestInit, "body"> {
  /** A plain object is sent as JSON; FormData (uploads) is sent as multipart. */
  body?: JsonBody | FormData;
}

export async function apiFetch<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { body, headers, ...rest } = options;
  const init: RequestInit = { ...rest, credentials: "include", headers: new Headers(headers) };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    (init.headers as Headers).set("Content-Type", "application/json");
  }

  const epoch = authEpoch;
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, init);
  } catch {
    throw new ApiError(0, { detail: "Could not reach the server.", code: "network_error" });
  }

  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/auth/") && epoch === authEpoch) onUnauthorized?.();
    throw new ApiError(response.status, await readErrorBody(response));
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

async function readErrorBody(response: Response): Promise<ApiErrorBody> {
  const fallback: ApiErrorBody = {
    detail: response.statusText || `Request failed (${response.status})`,
    code: `http_${response.status}`,
  };
  let data: unknown;
  try {
    data = await response.json();
  } catch {
    return fallback;
  }
  if (typeof data !== "object" || data === null) return fallback;
  const { detail, code } = data as { detail?: unknown; code?: unknown };
  return {
    // FastAPI validation errors put a list in `detail`; keep it readable.
    detail:
      typeof detail === "string" ? detail : detail !== undefined ? JSON.stringify(detail) : fallback.detail,
    code: typeof code === "string" ? code : fallback.code,
  };
}

export const api = {
  get: <T>(path: string) => apiFetch<T>(path),
  post: <T>(path: string, body?: JsonBody | FormData) => apiFetch<T>(path, { method: "POST", body }),
  patch: <T>(path: string, body?: JsonBody) => apiFetch<T>(path, { method: "PATCH", body }),
  delete: <T>(path: string) => apiFetch<T>(path, { method: "DELETE" }),
};
