import { useEffect, useState } from "react";

import { type ApiError, toApiError } from "../../api/client.ts";
import { getRepo } from "../../api/repos.ts";
import type { RepoDetail, RepoStatus } from "../../api/types.ts";

/** Workplan S-4: poll GET /repos/{id} every 2 s until the repo is ready or failed. */
export const POLL_MS = 2000;
/** Failed polls back off (4 s, 8 s, …) up to this, then keep retrying at it. */
const MAX_BACKOFF_MS = 15000;
/** Retries of a transient failure on the first load before the error card is shown. */
const INITIAL_RETRIES = 3;

export const IN_PROGRESS: readonly RepoStatus[] = ["queued", "scrubbing", "parsing"];

// Ingestion only moves forward. A response with an earlier status than one already shown is
// stale (sent before a newer one, or from a lagging replica) and is dropped.
const RANK: Record<RepoStatus, number> = { queued: 0, scrubbing: 1, parsing: 2, ready: 3, failed: 3 };

export type RepoPollState =
  | { status: "loading" }
  | { status: "error"; error: ApiError }
  /** `failures` counts consecutive failed polls since the last good response. */
  | { status: "loaded"; repo: RepoDetail; failures: number; lastError: ApiError | null };

export function useRepoPolling(repoId: number): { state: RepoPollState; retry: () => void } {
  const [state, setState] = useState<RepoPollState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let timer = 0;
    let controller: AbortController | null = null;
    let shown: RepoDetail | null = null;
    let failures = 0;
    let initialRetries = 0;

    // Each poll starts only after the previous one settles, so requests never overlap.
    const tick = async () => {
      controller = new AbortController();
      let repo: RepoDetail;
      try {
        repo = await getRepo(repoId, controller.signal);
      } catch (err) {
        if (cancelled) return;
        const error = toApiError(err);
        if (shown === null) {
          // Right after an upload a blip is likely (a restarting API, a dropped connection), so a
          // transient failure is retried quietly before the error card with its retry button.
          if (isTransient(error) && initialRetries < INITIAL_RETRIES) {
            initialRetries++;
            timer = window.setTimeout(() => void tick(), POLL_MS * initialRetries);
            return;
          }
          setState({ status: "error", error });
          return;
        }
        if (error.status === 404) {
          // Deleted while we were watching it.
          setState({ status: "error", error });
          return;
        }
        failures++;
        const current = shown;
        setState({ status: "loaded", repo: current, failures, lastError: error });
        timer = window.setTimeout(() => void tick(), Math.min(POLL_MS * 2 ** failures, MAX_BACKOFF_MS));
        return;
      }
      if (cancelled) return;
      failures = 0;
      if (shown === null || RANK[repo.status] >= RANK[shown.status]) shown = repo;
      const current = shown;
      setState({ status: "loaded", repo: current, failures: 0, lastError: null });
      if (IN_PROGRESS.includes(current.status)) timer = window.setTimeout(() => void tick(), POLL_MS);
    };

    setState({ status: "loading" });
    void tick();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      controller?.abort();
    };
  }, [repoId, attempt]);

  return { state, retry: () => setAttempt((n) => n + 1) };
}

/** Worth retrying without the student asking: no response, a server error, or rate limiting. */
function isTransient(error: ApiError): boolean {
  if (error.status === 0) return error.code === "network_error";
  return error.status >= 500 || error.status === 408 || error.status === 429;
}
