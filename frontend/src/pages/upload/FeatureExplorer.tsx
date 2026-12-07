import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { type ApiError, toApiError } from "../../api/client.ts";
import { listFeatures } from "../../api/repos.ts";
import type { FeatureSummary } from "../../api/types.ts";
import Card from "../../components/Card.tsx";
import FeatureGraphLoader from "../../components/feature-graph/FeatureGraphLoader.tsx";

// Screen 3, "Features in your code": pick a feature on the left, see its call graph on the right
// (docs/mockups/03-upload-codemap.html). The picked feature is kept in ?feature= so a link or the
// back button returns to it. Names and arrows only: no band colours and no model summary here.

type FeaturesState =
  | { status: "loading" }
  | { status: "loaded"; features: FeatureSummary[] }
  | { status: "error"; error: ApiError };

export default function FeatureExplorer({ repoId }: { repoId: number }) {
  const [state, setState] = useState<FeaturesState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [params, setParams] = useSearchParams();

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    listFeatures(repoId, controller.signal).then(
      (features) => !controller.signal.aborted && setState({ status: "loaded", features }),
      (err: unknown) => !controller.signal.aborted && setState({ status: "error", error: toApiError(err) }),
    );
    return () => controller.abort();
  }, [repoId, attempt]);

  const features = state.status === "loaded" ? state.features : [];
  const wanted = Number(params.get("feature"));
  // An unknown or missing ?feature= falls back to the first feature.
  const current = features.find((feature) => feature.id === wanted) ?? features[0];

  const pick = (featureId: number) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set("feature", String(featureId));
        return next;
      },
      { replace: true },
    );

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

      {state.status === "loaded" && features.length === 0 && (
        <p className="muted">
          Viva found no entry points (routes, <code>__main__</code> blocks or CLI commands), so there is nothing to
          review yet. Check the parse errors above, or upload a repo with an entry point.
        </p>
      )}

      {current && (
        <>
          <div className="layout feature-layout">
            <ul className="feature-list" aria-label="Features">
              {features.map((feature) => (
                <li key={feature.id}>
                  <button
                    type="button"
                    className={`feat feat-button${feature.id === current.id ? " on" : ""}`}
                    aria-pressed={feature.id === current.id}
                    onClick={() => pick(feature.id)}
                  >
                    {feature.name ?? <span className="pending-name">Naming pending</span>}
                    <small>
                      {feature.entry.label || feature.entry.qualname} · {plural(feature.node_count, "function")}
                    </small>
                  </button>
                </li>
              ))}
            </ul>
            <div className="feature-graph-pane">
              <FeatureGraphLoader
                key={current.id}
                repoId={repoId}
                featureId={current.id}
                label={`Feature graph for ${current.name ?? current.entry.label ?? current.entry.qualname}`}
              />
            </div>
          </div>
          <p className="note">
            Names and arrows only. Viva explains what a function does after you have tried to explain it in a mock
            review.
          </p>
          <div className="button-row">
            <Link className="btn" to={`/repos/${repoId}/practice?feature=${current.id}`}>
              Start a mock review on {current.name ?? "this feature"} →
            </Link>
          </div>
        </>
      )}
    </Card>
  );
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}
