import { useEffect, useState } from "react";

import { type ApiError, toApiError } from "../../api/client.ts";
import { getFeatureGraph } from "../../api/repos.ts";
import type { FeatureGraph as FeatureGraphData } from "../../api/types.ts";
import FeatureGraph, { type FeatureGraphProps } from "./FeatureGraph.tsx";

// Fetches one feature's graph and renders <FeatureGraph>, with its loading, empty and error
// states. Screens 3 and 5 both use this; screen 5 passes `bands` from the readiness report.

type GraphState =
  | { status: "loading" }
  | { status: "loaded"; graph: FeatureGraphData }
  | { status: "error"; error: ApiError };

interface FeatureGraphLoaderProps extends Omit<FeatureGraphProps, "graph"> {
  featureId: number;
}

export default function FeatureGraphLoader({ repoId, featureId, ...rest }: FeatureGraphLoaderProps) {
  const [state, setState] = useState<GraphState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    getFeatureGraph(repoId, featureId, controller.signal).then(
      (graph) => !controller.signal.aborted && setState({ status: "loaded", graph }),
      (err: unknown) => !controller.signal.aborted && setState({ status: "error", error: toApiError(err) }),
    );
    return () => controller.abort();
  }, [repoId, featureId, attempt]);

  if (state.status === "loading") {
    return (
      <div className="fg-placeholder" role="status">
        <p className="muted">Loading the graph…</p>
      </div>
    );
  }

  if (state.status === "error") {
    const notFound = state.error.status === 404;
    return (
      <div className="fg-placeholder" role="alert">
        <p className="error-text">
          {notFound ? "This feature no longer exists. Pick another one." : "The graph didn't load."}{" "}
          {!notFound && (
            <>
              {state.error.detail} <code>({state.error.code})</code>
            </>
          )}
        </p>
        {!notFound && (
          <div className="button-row">
            <button type="button" className="btn ghost small" onClick={() => setAttempt((n) => n + 1)}>
              Try again
            </button>
          </div>
        )}
      </div>
    );
  }

  if (state.graph.nodes.length === 0) {
    return (
      <div className="fg-placeholder">
        <p className="muted">This feature has no functions to show.</p>
      </div>
    );
  }

  return <FeatureGraph repoId={repoId} graph={state.graph} {...rest} />;
}
