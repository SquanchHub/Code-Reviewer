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

/** Wrap anything a call threw (a non-JSON body, a bug) as an ApiError, so pages handle one type. */
export function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  const detail = err instanceof Error ? err.message : "Unexpected response from the server.";
  return new ApiError(0, { detail, code: "unexpected_response" });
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
    throw new ApiError(response.status, parseErrorBody(response.status, response.statusText, await response.text()));
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export interface UploadProgress {
  loaded: number;
  total: number;
}

export interface UploadOptions {
  onProgress?: (progress: UploadProgress) => void;
  signal?: AbortSignal;
  /** Give up after this long with no upload progress and no response. */
  stallTimeoutMs?: number;
}

/** Default for UploadOptions.stallTimeoutMs. Long enough for the server to check a 20 MB zip. */
export const UPLOAD_STALL_MS = 60_000;

/**
 * POST a multipart form with upload progress (fetch can't report it, so this uses XHR).
 * Same cookie, error shape and 401 handling as apiFetch. An abort rejects with code "aborted";
 * no progress or response for `stallTimeoutMs` rejects with code "timeout".
 */
export function apiUpload<T>(path: string, form: FormData, options: UploadOptions = {}): Promise<T> {
  const { onProgress, signal, stallTimeoutMs = UPLOAD_STALL_MS } = options;
  const epoch = authEpoch;
  return new Promise<T>((resolve, reject) => {
    if (signal?.aborted) {
      reject(new ApiError(0, { detail: "The upload was cancelled.", code: "aborted" }));
      return;
    }
    const xhr = new XMLHttpRequest();
    let timer = 0;
    let timedOut = false;
    const onAbortSignal = () => xhr.abort();
    const armStallTimer = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        timedOut = true;
        xhr.abort();
      }, stallTimeoutMs);
    };
    // Every way the request ends goes through here, so the timer and the signal listener never outlive it.
    const settle = (outcome: () => void) => {
      window.clearTimeout(timer);
      signal?.removeEventListener("abort", onAbortSignal);
      outcome();
    };

    xhr.open("POST", `${API_BASE}${path}`);
    xhr.withCredentials = true;
    xhr.upload.onprogress = (event) => {
      armStallTimer();
      if (onProgress && event.lengthComputable) onProgress({ loaded: event.loaded, total: event.total });
    };
    xhr.onload = () =>
      settle(() => {
        if (xhr.status < 200 || xhr.status >= 300) {
          if (xhr.status === 401 && epoch === authEpoch) onUnauthorized?.();
          reject(new ApiError(xhr.status, parseErrorBody(xhr.status, xhr.statusText, xhr.responseText)));
          return;
        }
        if (xhr.status === 204 || xhr.responseText === "") {
          resolve(undefined as T);
          return;
        }
        try {
          resolve(JSON.parse(xhr.responseText) as T);
        } catch {
          reject(
            new ApiError(xhr.status, { detail: "Unexpected response from the server.", code: "unexpected_response" }),
          );
        }
      });
    xhr.onerror = () =>
      settle(() => reject(new ApiError(0, { detail: "Could not reach the server.", code: "network_error" })));
    xhr.onabort = () =>
      settle(() =>
        reject(
          timedOut
            ? new ApiError(0, { detail: "The upload stopped making progress.", code: "timeout" })
            : new ApiError(0, { detail: "The upload was cancelled.", code: "aborted" }),
        ),
      );
    signal?.addEventListener("abort", onAbortSignal, { once: true });
    armStallTimer();
    xhr.send(form);
  });
}

function parseErrorBody(status: number, statusText: string, text: string): ApiErrorBody {
  const fallback: ApiErrorBody = {
    detail: statusText || `Request failed (${status})`,
    code: `http_${status}`,
  };
  let data: unknown;
  try {
    data = JSON.parse(text);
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
