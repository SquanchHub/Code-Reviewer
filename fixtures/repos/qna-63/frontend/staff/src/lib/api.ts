const BASE = '/api';

// Declares this app's surface on every request — see the matching comment
// in frontend/student/src/lib/api.ts. "staff" does not grant anything by
// itself; the backend still resolves the caller's real course role first
// and only ever clamps toward STUDENT, never the reverse.
const APP_SURFACE = 'staff';

/** One redacted validation error from a 422 `VALIDATION_ERROR` body. */
export interface ValidationIssue {
  type: string;
  loc: (string | number)[];
  msg: string;
}

/**
 * A non-2xx response. `message` is the server's message (or `HTTP <status>`),
 * exactly as before, so existing callers are unaffected; `status`, `code`
 * and `issues` let a page explain the failure in more detail.
 */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code: string | null,
    readonly issues: ValidationIssue[]
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

async function apiError(res: Response): Promise<ApiError> {
  const err = (await res.json().catch(() => ({}))) as {
    error?: string;
    message?: string;
    detail?: unknown;
  };
  return new ApiError(
    err.message ?? `HTTP ${res.status}`,
    res.status,
    err.error ?? null,
    Array.isArray(err.detail) ? (err.detail as ValidationIssue[]) : []
  );
}

async function apiFetch<T>(path: string, opts: RequestInit = {}): Promise<T> {
  const token = localStorage.getItem('token');
  const res = await fetch(`${BASE}${path}`, {
    ...opts,
    headers: {
      'Content-Type': 'application/json',
      'X-App-Surface': APP_SURFACE,
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...((opts.headers as Record<string, string>) ?? {}),
    },
  });
  if (!res.ok) throw await apiError(res);
  const text = await res.text();
  return text ? (JSON.parse(text) as T) : ({} as T);
}

// Multipart uploads: the browser sets Content-Type (with the boundary) itself.
async function apiUpload<T>(path: string, form: FormData): Promise<T> {
  const token = localStorage.getItem('token');
  const res = await fetch(`${BASE}${path}`, {
    method: 'POST',
    body: form,
    headers: {
      'X-App-Surface': APP_SURFACE,
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
  });
  if (!res.ok) throw await apiError(res);
  return (await res.json()) as T;
}

export const api = {
  upload: <T>(path: string, form: FormData) => apiUpload<T>(path, form),
  get: <T>(path: string) => apiFetch<T>(path),
  post: <T>(path: string, body?: unknown) =>
    apiFetch<T>(path, {
      method: 'POST',
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),
  put: <T>(path: string, body?: unknown) =>
    apiFetch<T>(path, {
      method: 'PUT',
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),
  patch: <T>(path: string, body?: unknown) =>
    apiFetch<T>(path, {
      method: 'PATCH',
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }),
  delete: <T>(path: string) => apiFetch<T>(path, { method: 'DELETE' }),
};
