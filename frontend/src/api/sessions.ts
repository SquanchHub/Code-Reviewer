// Calls behind screen 4 (Mock review), A-4's backend/app/routers/sessions.py. Pages import these
// instead of building paths, so a shape change from §4.4 is fixed here and in types.ts only.
//
// No client-side timeouts: /next and /answers run the interviewer loop, where each model call may
// take 30 s and is retried once, so a short timeout would abandon requests the server completes.

import { api, apiFetch } from "./client.ts";
import type {
  AnswerResult,
  FlagCreated,
  NextQuestion,
  Session,
  SessionEnded,
  StartSessionRequest,
  SubmitAnswerRequest,
} from "./types.ts";

/** `SessionCreate.time_budget_min` bounds in the router (ge=1, le=MAX_BUDGET_MIN). */
export const MIN_BUDGET_MIN = 1;
export const MAX_BUDGET_MIN = 240;
/** `AnswerSubmit.text` max_length (MAX_ANSWER_CHARS). */
export const MAX_ANSWER_CHARS = 5000;
/** `FlagCreate.reason` max_length after the server strips whitespace (MAX_REASON_CHARS). */
export const MAX_REASON_CHARS = 1000;

/** POST /api/repos/{id}/sessions → 201 Session. Errors: 409 repo_not_ready, 404 feature_not_found. */
export function startSession(repoId: number, body: StartSessionRequest): Promise<Session> {
  return api.post<Session>(`/repos/${repoId}/sessions`, { ...body });
}

/** GET /api/sessions/{sid}: status, elapsed_s, answered count and the pending question (no feedback). */
export function getSession(sessionId: number, signal?: AbortSignal): Promise<Session> {
  return apiFetch<Session>(`/sessions/${sessionId}`, { signal });
}

/** POST /api/sessions/{sid}/next: the pending question, or the agent's next one. 409 time_up / no_questions_left. */
export function nextQuestion(sessionId: number): Promise<NextQuestion> {
  return api.post<NextQuestion>(`/sessions/${sessionId}/next`);
}

/** POST /api/sessions/{sid}/answers: score the pending question and unlock its explanation. */
export function submitAnswer(sessionId: number, body: SubmitAnswerRequest): Promise<AnswerResult> {
  return api.post<AnswerResult>(`/sessions/${sessionId}/answers`, { ...body });
}

/** POST /api/sessions/{sid}/end. Ending twice is a no-op on the server. */
export function endSession(sessionId: number): Promise<SessionEnded> {
  return api.post<SessionEnded>(`/sessions/${sessionId}/end`);
}

/** POST /api/answers/{aid}/flag → 201. 409 flag_exists / not_scored_yet. */
export function flagAnswer(answerId: number, reason: string): Promise<FlagCreated> {
  return api.post<FlagCreated>(`/answers/${answerId}/flag`, { reason });
}
