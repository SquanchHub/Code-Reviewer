import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { ApiError } from "../api/client.ts";
import { listRepos } from "../api/repos.ts";
import type { RepoStatus, RepoSummary } from "../api/types.ts";
import BandCounts from "../components/BandCounts.tsx";
import Card from "../components/Card.tsx";
import Chip from "../components/Chip.tsx";
import StatusPill from "../components/StatusPill.tsx";

// Screen 2 (docs/mockups/02-repos.html). Band counts only, never a readiness percentage.

/** Repos still moving through ingestion; the list re-polls while any are shown. */
const IN_PROGRESS: readonly RepoStatus[] = ["queued", "scrubbing", "parsing"];
const POLL_MS = 4000;

const PROGRESS_TEXT: Partial<Record<RepoStatus, string>> = {
  queued: "Uploaded and waiting to be processed.",
  scrubbing: "Removing secrets before anything is stored or sent to the model.",
  parsing: "Secrets removed. Building the Feature Graph from your code.",
};

/** Consecutive failed background polls before the list is marked as possibly out of date. */
const STALE_AFTER_FAILURES = 2;

type ReposState =
  | { status: "loading" }
  | { status: "loaded"; repos: RepoSummary[] }
  | { status: "error"; error: ApiError };

export default function Repos() {
  const [state, setState] = useState<ReposState>({ status: "loading" });
  const [pollFailures, setPollFailures] = useState(0);
  // Id of the newest GET /repos. Older responses (and any after unmount) are dropped.
  const latest = useRef(0);

  const load = useCallback(async (initial: boolean) => {
    const id = ++latest.current;
    if (initial) setState({ status: "loading" });
    try {
      const repos = await listRepos();
      if (id !== latest.current) return;
      setState({ status: "loaded", repos });
      setPollFailures(0);
    } catch (err) {
      if (id !== latest.current) return;
      // A failed background poll keeps the list on screen; the next poll tries again.
      if (initial) setState({ status: "error", error: toApiError(err) });
      else setPollFailures((n) => n + 1);
    }
  }, []);

  useEffect(() => {
    void load(true);
    return () => {
      latest.current++;
    };
  }, [load]);

  // Each poll is scheduled after the previous one settles, so requests never overlap.
  const polling = state.status === "loaded" && state.repos.some((repo) => IN_PROGRESS.includes(repo.status));
  useEffect(() => {
    if (!polling) return;
    let cancelled = false;
    let timer = 0;
    const tick = async () => {
      await load(false);
      if (!cancelled) timer = window.setTimeout(() => void tick(), POLL_MS);
    };
    timer = window.setTimeout(() => void tick(), POLL_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [polling, load]);

  // Tell screen-reader users when a repo they were waiting on finishes processing.
  const [announcement, setAnnouncement] = useState("");
  const lastStatus = useRef(new Map<number, RepoStatus>());
  useEffect(() => {
    if (state.status !== "loaded") return;
    const finished = state.repos.filter((repo) => {
      const before = lastStatus.current.get(repo.id);
      return before !== undefined && IN_PROGRESS.includes(before) && !IN_PROGRESS.includes(repo.status);
    });
    lastStatus.current = new Map(state.repos.map((repo) => [repo.id, repo.status]));
    if (finished.length > 0) {
      setAnnouncement(
        finished
          .map((repo) => (repo.status === "ready" ? `${repo.name} is ready to practise.` : `${repo.name} failed to process.`))
          .join(" "),
      );
    }
  }, [state]);

  return (
    <>
      <p className="sr-only" role="status">
        {announcement}
      </p>
      <div className="row page-title">
        <h1>Your repositories</h1>
        <Link className="btn" to="/upload">
          + Upload a repository
        </Link>
      </div>

      {state.status === "loading" && (
        <p className="muted" role="status">
          Loading your repositories…
        </p>
      )}

      {state.status === "error" && (
        <Card role="alert" title="Your repositories didn't load">
          <p className="muted">{failureText(state.error)} Your uploads are safe.</p>
          <p className="muted error-detail">
            {state.error.detail} <code>({state.error.code})</code>
          </p>
          <div className="button-row">
            <button type="button" className="btn" onClick={() => void load(true)}>
              Try again
            </button>
          </div>
        </Card>
      )}

      {state.status === "loaded" && state.repos.length === 0 && (
        <Card title="No repositories yet">
          <p className="muted">
            Upload a zip of an assignment you built for one of your courses. Viva scrubs secrets, maps its
            features as call graphs, then interviews you on it the way your reviewer will.
          </p>
          <div className="button-row">
            <Link className="btn" to="/upload">
              Upload your first repository
            </Link>
          </div>
        </Card>
      )}

      {state.status === "loaded" && state.repos.length > 0 && (
        <>
          {polling && pollFailures >= STALE_AFTER_FAILURES && (
            <p className="stale-warning" role="status">
              Statuses may be out of date: Viva couldn't refresh this list. Still retrying…
            </p>
          )}
          <ul className="repo-list" aria-label="Repositories">
            {state.repos.map((repo) => (
              <li key={repo.id}>
                <RepoCard repo={repo} />
              </li>
            ))}
          </ul>
          <p className="muted">
            No overall score: bands come from AI scoring, which can be wrong. Open a repo to see the evidence
            behind each band, or dispute it.
          </p>
        </>
      )}
    </>
  );
}

function RepoCard({ repo }: { repo: RepoSummary }) {
  const headingId = `repo-${repo.id}-name`;
  const inProgress = IN_PROGRESS.includes(repo.status);

  return (
    <Card aria-labelledby={headingId}>
      <div className="row">
        <div className="repo-head">
          <h2 id={headingId}>
            <Link className="repo-name" to={`/repos/${repo.id}`}>
              {repo.name}
            </Link>{" "}
            <Chip>
              {repo.course.code} · {repo.course.term}
            </Chip>
          </h2>
          <p className="muted">{metaLine(repo)}</p>
        </div>
        {repo.status === "ready" && (
          // Opens the S-6 setup (time budget, optional feature). No session is created here.
          <Link className="btn ghost" to={`/repos/${repo.id}/practice`}>
            {repo.session_count === 0 ? "Start practice" : "Practice again"} →
            <span className="sr-only"> on {repo.name}</span>
          </Link>
        )}
        {inProgress && (
          <Link className="btn ghost" to={`/repos/${repo.id}`}>
            View progress →<span className="sr-only"> for {repo.name}</span>
          </Link>
        )}
        {repo.status === "failed" && (
          <Link className="btn ghost" to={`/repos/${repo.id}`}>
            See what went wrong →<span className="sr-only"> with {repo.name}</span>
          </Link>
        )}
      </div>

      {repo.status === "ready" && (
        <>
          <p className="muted repo-bands-label">Functions by band, from your mock reviews:</p>
          <BandCounts counts={repo.band_counts} hideZero />
          <p className="muted repo-links">
            <Link to={`/repos/${repo.id}`}>
              Feature graph<span className="sr-only"> for {repo.name}</span>
            </Link>
            <span aria-hidden="true"> · </span>
            <Link to={`/repos/${repo.id}/report`}>
              Readiness report<span className="sr-only"> for {repo.name}</span>
            </Link>
          </p>
        </>
      )}

      {inProgress && (
        <p className="muted repo-status" aria-live="polite">
          <StatusPill status={repo.status} /> {PROGRESS_TEXT[repo.status]} This page updates on its own.
        </p>
      )}

      {repo.status === "failed" && (
        <p className="muted repo-status">
          <StatusPill status="failed" /> Viva couldn't process this upload. Open it for the reason, then{" "}
          <Link to="/upload">upload a fixed zip</Link>.
        </p>
      )}
    </Card>
  );
}

function metaLine(repo: RepoSummary): string {
  const parts = [`Uploaded ${formatDate(repo.uploaded_at)}`];
  if (repo.file_count > 0) parts.push(plural(repo.file_count, "file"));
  if (repo.status === "ready") {
    parts.push(plural(repo.feature_count, "feature"));
    parts.push(reviewedText(repo.session_count));
  }
  return parts.join(" · ");
}

function reviewedText(sessions: number): string {
  if (sessions === 0) return "not reviewed yet";
  if (sessions === 1) return "reviewed once";
  if (sessions === 2) return "reviewed twice";
  return `reviewed ${sessions} times`;
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

/** "Nov 14", or "Nov 14, 2025" outside the current year. */
function formatDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const sameYear = date.getFullYear() === new Date().getFullYear();
  return date.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: sameYear ? undefined : "numeric",
  });
}

function failureText(error: ApiError): string {
  if (error.code === "network_error") return "Viva couldn't reach the server. Check your connection and try again.";
  return "Something went wrong on our side. Try again in a moment.";
}

function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  const detail = err instanceof Error ? err.message : "Unexpected response from the server.";
  return new ApiError(0, { detail, code: "unexpected_response" });
}
