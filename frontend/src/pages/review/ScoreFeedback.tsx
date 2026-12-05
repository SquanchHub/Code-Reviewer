import { forwardRef, useId, useRef, useState } from "react";

import type { AnswerResult } from "../../api/types.ts";
import BandBadge from "../../components/BandBadge.tsx";
import CitationChip from "../../components/CitationChip.tsx";
import DisputeDialog from "./DisputeDialog.tsx";

export type DisputeState = "created" | "exists";

interface ScoreFeedbackProps {
  repoId: number;
  result: AnswerResult;
  /** Kept by the review page, so it survives this panel moving into "Earlier answers". */
  disputed: DisputeState | null;
  onDisputed: (outcome: DisputeState) => void;
}

// The result panel (mock-up `.score`). Everything here comes from the POST /answers response;
// nothing is filled in on the client. `band: null` is "not scored" (workplan F6), with no evidence.
const ScoreFeedback = forwardRef<HTMLHeadingElement, ScoreFeedbackProps>(function ScoreFeedback(
  { repoId, result, disputed, onDisputed },
  headingRef,
) {
  const headingId = useId();
  const [dialogOpen, setDialogOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const statusRef = useRef<HTMLParagraphElement>(null);
  const notScored = result.band === null;

  return (
    <section className="score" aria-labelledby={headingId}>
      <h3 id={headingId} ref={headingRef} tabIndex={-1} className="score-head">
        {notScored ? "Not scored" : "Your score"} <BandBadge band={result.band} />
      </h3>

      {result.evidence_quote !== null ? (
        <div className="score-block">
          <p className="muted">Evidence from your answer:</p>
          <blockquote className="evidence">“{result.evidence_quote}”</blockquote>
          {result.evidence_cite && (
            <p className="score-cite">
              <span className="muted">Code it was checked against: </span>
              <CitationChip cite={result.evidence_cite} repoId={repoId} />
            </p>
          )}
        </div>
      ) : (
        <p className="muted score-block">No evidence was recorded for this answer.</p>
      )}

      <div className="score-block">
        <p className="muted">Explanation (unlocked after your attempt):</p>
        <p className="explanation">{result.explanation}</p>
      </div>

      <div className="score-block">
        {disputed ? (
          <p ref={statusRef} tabIndex={-1} className="dispute-status" role="status">
            {disputed === "created"
              ? "Score disputed. An instructor will review it, and your report updates if the band changes."
              : "This score is already disputed and waiting for an instructor."}
          </p>
        ) : (
          <button ref={triggerRef} type="button" className="btn ghost small" onClick={() => setDialogOpen(true)}>
            Dispute this score
          </button>
        )}
      </div>

      {dialogOpen && (
        <DisputeDialog
          answerId={result.answer_id}
          onClose={() => {
            setDialogOpen(false);
            // After the modal closes; while it is open the rest of the page is inert.
            window.setTimeout(() => triggerRef.current?.focus(), 0);
          }}
          onDisputed={(outcome) => {
            setDialogOpen(false);
            onDisputed(outcome);
            window.setTimeout(() => statusRef.current?.focus(), 0);
          }}
        />
      )}
    </section>
  );
});

export default ScoreFeedback;
