import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { type ApiError, toApiError } from "../../api/client.ts";
import { listFeatures } from "../../api/repos.ts";
import type { FeatureSummary, RepoDetail, RepoError, RepoStatus, ScrubEntry } from "../../api/types.ts";
import Card from "../../components/Card.tsx";
import StatusPill from "../../components/StatusPill.tsx";
import { IN_PROGRESS, useRepoPolling } from "./useRepoPolling.ts";

// Screen 3 for one repo (/repos/:repoId): processing status, scrub report, parse errors and the
// feature list. The Feature Graph itself is S-5's <FeatureGraph>.

/** Consecutive failed polls before the page says the status may be out of date. */
const STALE_AFTER_FAILURES = 2;

const STEPS: { status: RepoStatus; label: string; detail: string }[] = [
  { status: "queued", label: "Uploaded", detail: "Waiting for a worker to pick it up." },
  { status: "scrubbing", label: "Scrubbing secrets", detail: "Removing secrets before anything is stored." },
  { status: "parsing", label: "Building the Feature Graph", detail: "Parsing your code for entry points and calls." },
  { status: "ready", label: "Ready", detail: "" },
];

export default function RepoStatusView({ repoId }: { repoId: number }) {
  const { state, retry } = useRepoPolling(repoId);
  const announcement = useStatusAnnouncement(state.status === "loaded" ? state.repo : null);

  if (state.status === "loading") {
    return (
      <p className="muted" role="status">
        Loading this repository…
      </p>
    );
  }

  if (state.status === "error") {
    const notFound = state.error.status === 404;
    return (
      <Card role="alert" title={notFound ? "Repository not found" : "This repository didn't load"}>
        <p className="muted">
          {notFound
            ? "It may have been deleted, or the link is wrong."
            : state.error.code === "network_error"
              ? "Viva couldn't reach the server. Check your connection and try again."
              : "Something went wrong on our side. Try again in a moment."}
        </p>
        <p className="muted error-detail">
          {state.error.detail} <code>({state.error.code})</code>
        </p>
        <div className="button-row">
          {!notFound && (
            <button type="button" className="btn" onClick={retry}>
              Try again
            </button>
          )}
          <Link className="btn ghost" to="/repos">
            Back to my repos
          </Link>
        </div>
      </Card>
    );
  }

  const { repo, failures, lastError } = state;
  const inProgress = IN_PROGRESS.includes(repo.status);
  const scrubDone = repo.status === "parsing" || repo.status === "ready" || repo.scrub.length > 0;
  const parseErrors = repo.error?.parse_errors ?? [];

  return (
    <>
      <p className="sr-only" role="status" aria-live="polite">
        {announcement}
      </p>
      <div className="row page-title">
        <div className="repo-head">
          <h1>{repo.name}</h1>
          <p className="muted">
            Upload &amp; Feature Graph{repo.file_count > 0 && ` · ${plural(repo.file_count, "file")}`}
          </p>
        </div>
        <StatusPill status={repo.status} />
      </div>

      {inProgress && failures >= STALE_AFTER_FAILURES && (
        <p className="stale-warning" role="status">
          Status may be out of date: Viva couldn't refresh it ({lastError?.detail ?? "network error"}). Still
          retrying…
        </p>
      )}

      {inProgress && (
        <Card title="Processing your upload">
          <ProgressSteps status={repo.status} />
          <p className="muted">This page updates on its own. You can leave it and come back from My repos.</p>
        </Card>
      )}

      {repo.status === "failed" && <FailedCard error={repo.error} />}

      {scrubDone && (
        <Card title="Scrub report">
          <ScrubReport entries={repo.scrub} fileCount={repo.file_count} />
        </Card>
      )}

      {parseErrors.length > 0 && <ParseErrors errors={parseErrors} />}

      {repo.status === "ready" && <FeatureList repoId={repo.id} />}
    </>
  );
}

function ProgressSteps({ status }: { status: RepoStatus }) {
  const at = STEPS.findIndex((step) => step.status === status);
  return (
    <ol className="progress-steps">
      {STEPS.map((step, i) => {
        const state = i < at ? "done" : i === at ? "current" : "todo";
        return (
          <li key={step.status} className={`step-${state}`} aria-current={state === "current" ? "step" : undefined}>
            <span className="step-mark" aria-hidden="true">
              {state === "done" ? "✓" : i + 1}
            </span>
            <span>
              <b>{step.label}</b>
              <span className="sr-only">{state === "done" ? " (done)" : state === "todo" ? " (not started)" : ""}</span>
              {state === "current" && step.detail && <span className="muted step-detail">{step.detail}</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function FailedCard({ error }: { error: RepoError | null }) {
  return (
    <Card role="alert" title="Viva couldn't process this upload" className="card-failed">
      <p>{error?.fatal ?? "Processing stopped without a reason. Try uploading the zip again."}</p>
      <p className="muted">Fix the zip if needed, then upload it again.</p>
      <div className="button-row">
        <Link className="btn" to="/upload">
          Upload a fixed zip
        </Link>
        <Link className="btn ghost" to="/repos">
          Back to my repos
        </Link>
      </div>
    </Card>
  );
}

// Counts per file only. GET /repos/{id} never carries the secret values, and only `path` and
// `redaction_count` are read here, so nothing else the server might add is ever rendered.
function ScrubReport({ entries, fileCount }: { entries: ScrubEntry[]; fileCount: number }) {
  const redacted = entries
    .filter((entry) => entry.redaction_count > 0)
    .map(({ path, redaction_count }) => ({ path, redaction_count }))
    .sort((a, b) => b.redaction_count - a.redaction_count || a.path.localeCompare(b.path));
  const total = redacted.reduce((sum, entry) => sum + entry.redaction_count, 0);
  const checked = fileCount > 0 ? ` in ${plural(fileCount, "file")}` : "";

  if (redacted.length === 0) {
    return (
      <p className="ok scrub-summary">
        ✓ Scrubbed before analysis: no secrets found{checked}. Secrets never reach the model.
      </p>
    );
  }
  return (
    <>
      <p className="ok scrub-summary">
        ✓ Scrubbed before analysis: {plural(total, "secret")} removed from {plural(redacted.length, "file")}. Secrets
        never reach the model.
      </p>
      <div className="table-scroll">
        <table>
          <caption className="sr-only">Redactions per file</caption>
          <thead>
            <tr>
              <th scope="col">File</th>
              <th scope="col" className="num">
                Redactions
              </th>
            </tr>
          </thead>
          <tbody>
            {redacted.map((entry) => (
              <tr key={entry.path}>
                <td>
                  <code className="path">{entry.path}</code>
                </td>
                <td className="num">{entry.redaction_count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="note">
        Each secret was replaced with a <code>[REDACTED:&lt;type&gt;]</code> marker naming what was found (for example{" "}
        <code>[REDACTED:AWS Access Key]</code>) before your code was stored. Viva shows counts only and never keeps the
        original values. Files like <code>.env</code> and <code>*.pem</code> are redacted whole.
      </p>
    </>
  );
}

function ParseErrors({ errors }: { errors: RepoError["parse_errors"] }) {
  return (
    <Card title={`Files Viva couldn't parse (${errors.length})`}>
      <p className="muted">
        These files are left out of the Feature Graph, so you won't be asked about them. Everything else was parsed.
      </p>
      <ul className="parse-errors">
        {errors.map((error, i) => (
          <li key={`${error.path}:${i}`}>
            <code className="path">{error.path}</code>
            <span className="muted">{error.message}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

type FeaturesState =
  | { status: "loading" }
  | { status: "loaded"; features: FeatureSummary[] }
  | { status: "error"; error: ApiError };

function FeatureList({ repoId }: { repoId: number }) {
  const [state, setState] = useState<FeaturesState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    listFeatures(repoId, controller.signal).then(
      (features) => !controller.signal.aborted && setState({ status: "loaded", features }),
      (err: unknown) => !controller.signal.aborted && setState({ status: "error", error: toApiError(err) }),
    );
    return () => controller.abort();
  }, [repoId, attempt]);

  return (
    <Card title="Features in your code">
      <p className="muted feature-intro">
        Each feature starts at an entry point (a route, <code>__main__</code> or a CLI command). Arrows are calls found
        by parsing your code, not by AI.
      </p>

      {state.status === "loading" && (
        <p className="muted" role="status">
          Loading features…
        </p>
      )}

      {state.status === "error" && (
        <div role="alert">
          <p className="error-text">
            The feature list didn't load. {state.error.detail} <code>({state.error.code})</code>
          </p>
          <div className="button-row">
            <button type="button" className="btn ghost small" onClick={() => setAttempt((n) => n + 1)}>
              Try again
            </button>
          </div>
        </div>
      )}

      {state.status === "loaded" && state.features.length === 0 && (
        <p className="muted">
          Viva found no entry points (routes, <code>__main__</code> blocks or CLI commands), so there is nothing to
          review yet. Check the parse errors above, or upload a repo with an entry point.
        </p>
      )}

      {state.status === "loaded" && state.features.length > 0 && (
        <>
          <ul className="feature-list" aria-label="Features">
            {state.features.map((feature) => (
              <li key={feature.id} className="feat">
                {feature.name ?? <span className="pending-name">Naming pending</span>}
                <small>
                  {feature.entry.label} · {plural(feature.node_count, "function")}
                </small>
              </li>
            ))}
          </ul>
          <p className="note">
            Names and arrows only. Viva explains what a function does after you have tried to explain it in a mock
            review.
          </p>
          <div className="button-row">
            <Link className="btn" to={`/repos/${repoId}/practice`}>
              Start a mock review →
            </Link>
          </div>
        </>
      )}
    </Card>
  );
}

/** Screen-reader text for status changes after the first load ("Scrubbing secrets.", "Ready."). */
function useStatusAnnouncement(repo: RepoDetail | null): string {
  const [text, setText] = useState("");
  const last = useRef<RepoStatus | null>(null);
  const status = repo?.status ?? null;
  useEffect(() => {
    if (status === null) return;
    if (last.current !== null && last.current !== status) {
      setText(
        status === "ready"
          ? "Processing finished. Your repository is ready."
          : status === "failed"
            ? "Processing failed."
            : `${STEPS.find((step) => step.status === status)?.label ?? status}.`,
      );
    }
    last.current = status;
  }, [status]);
  return text;
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}
