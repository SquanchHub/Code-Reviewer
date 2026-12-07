import type { ApiError } from "../../api/client.ts";
import type { Session } from "../../api/types.ts";

// Decisions behind the review page's error handling and automatic ending, kept free of React so
// they can be unit-tested (review/flow.test.ts). MockReview.tsx carries them out.
//
// Mastery, and so the readiness report, is recomputed only by POST /sessions/{sid}/end (A-4 calls
// `recompute_mastery` there), so no message here may say a scored answer already counts.

export type Action = "next" | "answer" | "end";

/** Whether a follow-up is waiting after scoring: unknown while "checking", or if the check kept failing. */
export type FollowUpCheck = boolean | "checking" | "unknown";

/** What the page should do about a failed /next, /answers or /end. */
export type ErrorPlan =
  /** 401: the client already signs the user out app-wide. */
  | { kind: "ignore" }
  | { kind: "not_found" }
  /** 503 model_unavailable: the session is still active; offer a retry. */
  | { kind: "outage" }
  | { kind: "session_ended" }
  | { kind: "time_up" }
  | { kind: "exhausted" }
  /** The page's question isn't the pending one any more: resync and show what is. */
  | { kind: "not_current" }
  /** No usable response, and the request may still have taken effect: resync to find out. */
  | { kind: "check_session" }
  /** No usable response for /next: retrying returns the pending question, so just offer it. */
  | { kind: "network" }
  | { kind: "failed"; text: string };

export function planActionError(error: ApiError, action: Action): ErrorPlan {
  if (error.status === 401) return { kind: "ignore" };
  if (error.status === 404) return { kind: "not_found" };
  switch (error.code) {
    case "model_unavailable":
      return { kind: "outage" };
    case "session_ended":
      return { kind: "session_ended" };
    case "time_up":
      return { kind: "time_up" };
    case "no_questions_left":
      return { kind: "exhausted" };
    case "not_current_question":
      return { kind: "not_current" };
  }
  if (isLostResponse(error)) return action === "next" ? { kind: "network" } : { kind: "check_session" };
  return { kind: "failed", text: actionErrorText(action, error) };
}

/** No usable response: the request didn't arrive, the response was lost, or a gateway failed. */
export function isLostResponse(error: ApiError): boolean {
  if (error.status === 0) return error.code === "network_error" || error.code === "unexpected_response";
  return error.status >= 500 || error.status === 408 || error.status === 429;
}

export function actionErrorText(action: Action, error: ApiError): string {
  if (error.status === 422) {
    return action === "answer" ? "The server didn't accept this answer. Check its length and try again." : "The server refused this request.";
  }
  if (action === "answer") return "Your answer wasn't scored. It is still here; try again.";
  if (action === "next") return "The next question didn't load.";
  return "The review didn't end.";
}

/**
 * After an /answers or /end whose response was lost, what GET /sessions (`s`, null if that failed
 * too) says happened: "done" (scored / ended), "ended" (an answer met an ended session), "not_done"
 * (safe to retry as is) or "unknown".
 */
export type LostOutcome = "done" | "ended" | "not_done" | "unknown";

export function lostOutcome(action: "answer" | "end", s: Session | null, askedQuestionId?: number): LostOutcome {
  if (s === null) return "unknown";
  if (action === "end") return s.status === "ended" ? "done" : "not_done";
  if (s.status === "ended") return "ended";
  // Scoring clears or replaces the pending question; it is still this one only if it wasn't scored.
  return s.current?.question.id === askedQuestionId ? "not_done" : "done";
}

/** Page state the automatic end depends on. */
export interface AutoEndState {
  live: boolean;
  timeUp: boolean;
  /** A /next, /answers or /end is in flight. */
  busy: boolean;
  stage: "idle" | "answering" | "feedback";
  /** For "feedback": whether a follow-up is waiting. */
  followUp?: FollowUpCheck;
}

/**
 * Whether the page may try to end the review on its own: time is up, nothing is in flight, and no
 * question is on screen or possibly waiting (a follow-up still being checked, or unknown, blocks it).
 * The server is asked again before /end is sent (`autoEndDecision`).
 */
export function canAutoEnd(state: AutoEndState): boolean {
  if (!state.live || !state.timeUp || state.busy) return false;
  if (state.stage === "idle") return true;
  return state.stage === "feedback" && state.followUp === false;
}

/** What a fresh GET /sessions says about ending automatically now. */
export type AutoEndDecision = "end" | "pending_question" | "ended" | "not_yet";

export function autoEndDecision(s: Session, serverTimeUp: boolean): AutoEndDecision {
  if (s.status === "ended") return "ended";
  // A question (or follow-up) the server still expects an answer to is never cut off.
  if (s.current !== null) return "pending_question";
  return serverTimeUp || s.elapsed_s >= s.time_budget_min * 60 ? "end" : "not_yet";
}

// ---- Wording ----

/** not_current_question: the page's question had been answered elsewhere. */
export const ANSWERED_ELSEWHERE =
  "That question was already answered, in another tab or by an earlier submit whose reply didn't arrive. " +
  "The answer is saved, but its feedback can't be shown on this page. Your readiness report includes it once " +
  "this review ends. This is where your review is now.";

/** An /answers response was lost, but the session shows the answer was scored. */
export const SCORED_BUT_LOST =
  "Your answer reached Viva and was scored, but the result didn't come back to this page, so its band, evidence " +
  "and explanation can't be shown or disputed here. Your readiness report includes it once this review ends.";

/** Shown when /end may not have worked. `auto`: the page tried to end the review itself. */
export function endFailureText(auto: boolean, outcome: "not_done" | "unknown"): string {
  const lead = auto ? "Time's up, but Viva couldn't end the review automatically." : "Viva couldn't reach the server.";
  return outcome === "unknown"
    ? `${lead} It can't tell whether the review ended. Your progress is saved, and ending again is safe.`
    : `${lead} The review hasn't ended yet, and your progress is saved.`;
}

export const AUTO_ENDED =
  "Time's up, so Viva ended this review and updated your readiness report with its scored answers. You can still " +
  "read and dispute the feedback on this page.";
