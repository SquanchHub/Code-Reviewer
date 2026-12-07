import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { type ApiError, toApiError } from "../api/client.ts";
import { getRepo, listFeatures } from "../api/repos.ts";
import { MAX_BUDGET_MIN, MIN_BUDGET_MIN, startSession } from "../api/sessions.ts";
import type { FeatureSummary, RepoDetail } from "../api/types.ts";
import Card from "../components/Card.tsx";
import StatusPill from "../components/StatusPill.tsx";

// Screen 4, start dialog (/repos/:repoId/practice). Picks a time budget and an optional feature
// focus (preselected from ?feature={id}, which the Feature Graph links to). The session is
// created only when the student confirms, then the page moves on to /sessions/{sid}.

const PRESETS = [10, 20, 30] as const;
const DEFAULT_BUDGET = 20;
const ALL_FEATURES = "";

type LoadState =
  | { status: "loading" }
  | { status: "error"; error: ApiError }
  | { status: "loaded"; repo: RepoDetail; features: FeatureSummary[] };

export default function PracticeSetup() {
  const { repoId } = useParams();
  const id = Number(repoId);
  if (!Number.isInteger(id) || id <= 0) {
    return (
      <Card role="alert" title="Repository not found">
        <p className="muted">“{repoId}” isn't a repository link.</p>
      </Card>
    );
  }
  // Keyed so moving between repos starts from a clean form.
  return <PracticeSetupInner key={id} repoId={id} />;
}

function PracticeSetupInner({ repoId }: { repoId: number }) {
  const [state, setState] = useState<LoadState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    Promise.all([getRepo(repoId, controller.signal), listFeatures(repoId, controller.signal)]).then(
      ([repo, features]) => {
        if (!controller.signal.aborted) setState({ status: "loaded", repo, features });
      },
      (err: unknown) => {
        if (!controller.signal.aborted) setState({ status: "error", error: toApiError(err) });
      },
    );
    return () => controller.abort();
  }, [repoId, attempt]);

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
          {notFound ? "It may have been deleted, or the link is wrong." : failureText(state.error)}
        </p>
        <p className="muted error-detail">
          {state.error.detail} <code>({state.error.code})</code>
        </p>
        <div className="button-row">
          {!notFound && (
            <button type="button" className="btn" onClick={() => setAttempt((n) => n + 1)}>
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

  const { repo, features } = state;
  if (repo.status !== "ready") {
    return (
      <>
        <h1 className="page-title">Start a mock review</h1>
        <Card title={repo.name}>
          <p className="muted">
            <StatusPill status={repo.status} />{" "}
            {repo.status === "failed"
              ? "Viva couldn't process this upload, so there is nothing to review."
              : "This repository is still being processed. Reviews open once its Feature Graph is ready."}
          </p>
          <div className="button-row">
            <Link className="btn ghost" to={`/repos/${repo.id}`}>
              {repo.status === "failed" ? "See what went wrong" : "View progress"}
            </Link>
          </div>
        </Card>
      </>
    );
  }
  // Refreshed in place (no loading state), so the form and its error message stay on screen.
  const refreshFeatures = () => {
    listFeatures(repo.id).then(
      (fresh) => setState((s) => (s.status === "loaded" ? { ...s, features: fresh } : s)),
      () => undefined, // The old list stays; the error already on screen says to pick again.
    );
  };
  return <SetupForm repo={repo} features={features} onFeaturesStale={refreshFeatures} />;
}

interface SetupFormProps {
  repo: RepoDetail;
  features: FeatureSummary[];
  /** The server no longer knows the chosen feature; reload the list. */
  onFeaturesStale: () => void;
}

function SetupForm({ repo, features, onFeaturesStale }: SetupFormProps) {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const ids = { budget: useId(), custom: useId(), customError: useId(), feature: useId(), linkNote: useId() };

  // ?feature={id} from the Feature Graph. Anything that isn't one of this repo's features is ignored.
  const linked = searchParams.get("feature");
  const linkedFeature = linked === null ? undefined : features.find((f) => String(f.id) === linked);
  const badLink = linked !== null && linkedFeature === undefined;

  const [preset, setPreset] = useState<number | "custom">(DEFAULT_BUDGET);
  const [custom, setCustom] = useState("");
  const [budgetError, setBudgetError] = useState<string | null>(null);
  const [featureId, setFeatureId] = useState(linkedFeature ? String(linkedFeature.id) : ALL_FEATURES);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);
  // Set synchronously, so a double click or Enter + click can't send two POSTs before re-render.
  const inFlight = useRef(false);
  const customRef = useRef<HTMLInputElement>(null);

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (inFlight.current) return;

    const budget = preset === "custom" ? parseBudget(custom) : preset;
    if (budget === null) {
      setBudgetError(`Enter a whole number of minutes from ${MIN_BUDGET_MIN} to ${MAX_BUDGET_MIN}.`);
      customRef.current?.focus();
      return;
    }
    setBudgetError(null);

    inFlight.current = true;
    setStarting(true);
    setError(null);
    try {
      const session = await startSession(repo.id, {
        time_budget_min: budget,
        ...(featureId === ALL_FEATURES ? {} : { feature_id: Number(featureId) }),
      });
      // Replace: Back from the review returns to where the student came from, not to this form.
      navigate(`/sessions/${session.id}`, { replace: true });
    } catch (err) {
      const apiError = toApiError(err);
      inFlight.current = false;
      setStarting(false);
      setError(apiError);
      if (apiError.code === "feature_not_found") {
        setFeatureId(ALL_FEATURES);
        onFeaturesStale();
      }
    }
  };

  const focused = features.find((f) => String(f.id) === featureId);

  return (
    <>
      <h1 className="page-title">Start a mock review</h1>
      <Card title={repo.name}>
        <p className="muted setup-intro">
          Viva asks one question at a time about your code, the way your reviewer will. Answer in your own words
          before you see any explanation. You can end the review at any time.
        </p>

        <form onSubmit={(event) => void onSubmit(event)} noValidate>
          <fieldset className="budget-options" disabled={starting}>
            <legend className="field-label">Time budget</legend>
            <div className="choice-row">
              {PRESETS.map((minutes) => (
                <label key={minutes} className={`choice${preset === minutes ? " on" : ""}`}>
                  <input
                    type="radio"
                    name={ids.budget}
                    checked={preset === minutes}
                    onChange={() => {
                      setPreset(minutes);
                      setBudgetError(null);
                    }}
                  />
                  {minutes} min
                </label>
              ))}
              <label className={`choice${preset === "custom" ? " on" : ""}`}>
                <input
                  type="radio"
                  name={ids.budget}
                  checked={preset === "custom"}
                  onChange={() => {
                    setPreset("custom");
                    window.setTimeout(() => customRef.current?.focus(), 0);
                  }}
                />
                Other
              </label>
            </div>
            {preset === "custom" && (
              <div className="custom-budget">
                <label htmlFor={ids.custom} className="field-label">
                  Minutes ({MIN_BUDGET_MIN}–{MAX_BUDGET_MIN})
                </label>
                <input
                  ref={customRef}
                  id={ids.custom}
                  type="number"
                  inputMode="numeric"
                  min={MIN_BUDGET_MIN}
                  max={MAX_BUDGET_MIN}
                  step={1}
                  value={custom}
                  onChange={(event) => {
                    setCustom(event.target.value);
                    setBudgetError(null);
                  }}
                  aria-invalid={budgetError !== null || undefined}
                  aria-describedby={budgetError ? ids.customError : undefined}
                />
                {budgetError && (
                  <p id={ids.customError} className="field-error" role="alert">
                    {budgetError}
                  </p>
                )}
              </div>
            )}
          </fieldset>

          <label htmlFor={ids.feature} className="field-label">
            Focus
          </label>
          <select
            id={ids.feature}
            className="course-select"
            value={featureId}
            disabled={starting}
            onChange={(event) => setFeatureId(event.target.value)}
            aria-describedby={badLink ? ids.linkNote : undefined}
          >
            <option value={ALL_FEATURES}>All features (mixed questions)</option>
            {features.map((f) => (
              <option key={f.id} value={String(f.id)}>
                {featureLabel(f)}
              </option>
            ))}
          </select>
          {badLink && (
            <p id={ids.linkNote} className="field-note muted">
              The feature in your link isn't part of this repository, so the review covers all features unless you
              pick one.
            </p>
          )}

          {error && (
            <div className="upload-error" role="alert">
              <p>{startErrorText(error)}</p>
              <p className="muted">
                {error.detail} <code>({error.code})</code>
              </p>
            </div>
          )}

          <div className="button-row">
            <button type="submit" className="btn" disabled={starting}>
              {starting ? "Starting…" : "Start mock review"}
            </button>
            <Link className="btn ghost" to={`/repos/${repo.id}`}>
              Back to the Feature Graph
            </Link>
          </div>
          <p className="muted setup-summary" aria-live="polite">
            {starting
              ? "Starting your review…"
              : focused
                ? `Questions will focus on ${featureLabel(focused)}.`
                : "Questions will be drawn from every feature."}
          </p>
        </form>
      </Card>
    </>
  );
}

/** A whole number of minutes in the router's range, or null. */
function parseBudget(text: string): number | null {
  if (!/^\d+$/.test(text.trim())) return null;
  const n = Number(text.trim());
  return n >= MIN_BUDGET_MIN && n <= MAX_BUDGET_MIN ? n : null;
}

/** The model's name when there is one, else the entry point (naming may still be pending). */
function featureLabel(f: FeatureSummary): string {
  return f.name ?? f.entry.label;
}

function startErrorText(error: ApiError): string {
  switch (error.code) {
    case "repo_not_ready":
      return "This repository is still being processed. Try again once it's ready.";
    case "feature_not_found":
      return "That feature is no longer in this repository. The list has been refreshed; pick again.";
    case "network_error":
      return "Viva couldn't reach the server, so it can't confirm the review started. Try again.";
  }
  if (error.status === 404) return "This repository no longer exists.";
  if (error.status === 422) return "The server didn't accept these settings.";
  return "The review didn't start. Try again in a moment.";
}

function failureText(error: ApiError): string {
  return error.code === "network_error"
    ? "Viva couldn't reach the server. Check your connection and try again."
    : "Something went wrong on our side. Try again in a moment.";
}
