import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { type ApiError, toApiError } from "../../api/client.ts";
import { MAX_REASON_CHARS, flagAnswer } from "../../api/sessions.ts";

interface DisputeDialogProps {
  answerId: number;
  onClose: () => void;
  /** The score is now disputed: "created" by this dialog, or "exists" (an open flag was already there). */
  onDisputed: (outcome: "created" | "exists") => void;
}

// "Dispute this score" (screen 4) → POST /answers/{aid}/flag. A native modal <dialog> keeps focus
// inside and closes on Escape. An instructor of the course reviews the flag without the student's name.
export default function DisputeDialog({ answerId, onClose, onDisputed }: DisputeDialogProps) {
  const ids = { title: useId(), reason: useId(), help: useId(), error: useId() };
  const dialogRef = useRef<HTMLDialogElement>(null);
  const reasonRef = useRef<HTMLTextAreaElement>(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const inFlight = useRef(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (dialog && !dialog.open) dialog.showModal();
    reasonRef.current?.focus();
    return () => dialog?.close();
  }, []);

  const onSubmit = async (event: FormEvent) => {
    event.preventDefault();
    if (inFlight.current) return;
    // The server strips whitespace, then needs 1–1000 characters.
    const trimmed = reason.trim();
    if (trimmed.length === 0) {
      setError("Say why you think this score is wrong.");
      reasonRef.current?.focus();
      return;
    }
    if (trimmed.length > MAX_REASON_CHARS) {
      setError(`Keep the reason to ${MAX_REASON_CHARS} characters or fewer.`);
      reasonRef.current?.focus();
      return;
    }
    inFlight.current = true;
    setSending(true);
    setError(null);
    try {
      await flagAnswer(answerId, trimmed);
      onDisputed("created");
    } catch (err) {
      const apiError = toApiError(err);
      // An earlier attempt whose response was lost may have created the flag already.
      if (apiError.code === "flag_exists") {
        onDisputed("exists");
        return;
      }
      inFlight.current = false;
      setSending(false);
      setError(flagErrorText(apiError));
    }
  };

  return (
    <dialog
      ref={dialogRef}
      className="dialog"
      aria-labelledby={ids.title}
      onCancel={(event) => {
        event.preventDefault();
        if (!inFlight.current) onClose();
      }}
    >
      <form onSubmit={(event) => void onSubmit(event)} noValidate>
        <h2 id={ids.title}>Dispute this score</h2>
        <p className="muted">
          An instructor for your course will review the score without seeing your name, and can keep it or change
          the band.
        </p>
        <label htmlFor={ids.reason} className="field-label dialog-label">
          Why is the score wrong?
        </label>
        <textarea
          ref={reasonRef}
          id={ids.reason}
          rows={4}
          maxLength={MAX_REASON_CHARS}
          value={reason}
          readOnly={sending}
          onChange={(event) => {
            setReason(event.target.value);
            setError(null);
          }}
          aria-invalid={error !== null || undefined}
          aria-describedby={error ? `${ids.error} ${ids.help}` : ids.help}
        />
        <p id={ids.help} className="field-note muted">
          {reason.trim().length} / {MAX_REASON_CHARS} characters
        </p>
        {error && (
          <p id={ids.error} className="field-error" role="alert">
            {error}
          </p>
        )}
        <div className="button-row">
          <button type="submit" className="btn" disabled={sending}>
            {sending ? "Sending…" : "Send dispute"}
          </button>
          <button type="button" className="btn ghost" disabled={sending} onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </dialog>
  );
}

function flagErrorText(error: ApiError): string {
  switch (error.code) {
    case "not_scored_yet":
      return "This answer hasn't been through scoring yet, so there is no score to dispute.";
    case "network_error":
      return "Viva couldn't reach the server. Your reason is still here; try again.";
  }
  if (error.status === 404) return "This answer no longer exists.";
  if (error.status === 422) return `Give a reason of 1 to ${MAX_REASON_CHARS} characters.`;
  return "The dispute wasn't sent. Try again in a moment.";
}
