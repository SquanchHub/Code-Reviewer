import { describe, expect, it } from "vitest";

import { ApiError } from "../../api/client.ts";
import type { Session } from "../../api/types.ts";
import {
  ANSWERED_ELSEWHERE,
  AUTO_ENDED,
  SCORED_BUT_LOST,
  autoEndDecision,
  canAutoEnd,
  endFailureText,
  isLostResponse,
  lostOutcome,
  planActionError,
} from "./flow.ts";

const err = (status: number, code: string) => new ApiError(status, { detail: "x", code });
const network = err(0, "network_error");

function session(over: Partial<Session> = {}): Session {
  return {
    id: 7,
    repo_id: 3,
    status: "active",
    time_budget_min: 10,
    started_at: "2026-12-07T10:00:00+00:00",
    elapsed_s: 0,
    answered: 0,
    current: null,
    ...over,
  };
}

function pendingQuestion(id: number, parentAnswerId: number | null = null): Session["current"] {
  return {
    question: {
      id,
      type: "why",
      text: "Why?",
      feature_id: 1,
      cite: { file_id: 1, path: "a.py", start: 1, end: 2 },
    },
    parent_answer_id: parentAnswerId,
  };
}

describe("planActionError (onActionError's decisions)", () => {
  it("maps the session codes for every action", () => {
    for (const action of ["next", "answer", "end"] as const) {
      expect(planActionError(err(503, "model_unavailable"), action)).toEqual({ kind: "outage" });
      expect(planActionError(err(409, "session_ended"), action)).toEqual({ kind: "session_ended" });
      expect(planActionError(err(409, "not_current_question"), action)).toEqual({ kind: "not_current" });
    }
    expect(planActionError(err(409, "time_up"), "next")).toEqual({ kind: "time_up" });
    expect(planActionError(err(409, "no_questions_left"), "next")).toEqual({ kind: "exhausted" });
  });

  it("treats model_unavailable as an outage, not a lost response, although it is a 503", () => {
    expect(planActionError(err(503, "model_unavailable"), "answer").kind).toBe("outage");
  });

  it("leaves 401 to the app-wide handler and 404 to the not-found view", () => {
    expect(planActionError(err(401, "not_authenticated"), "answer")).toEqual({ kind: "ignore" });
    expect(planActionError(err(404, "not_found"), "end")).toEqual({ kind: "not_found" });
  });

  it("checks the session after an uncertain /answers or /end, and just offers a retry for /next", () => {
    expect(planActionError(network, "answer")).toEqual({ kind: "check_session" });
    expect(planActionError(network, "end")).toEqual({ kind: "check_session" });
    expect(planActionError(err(502, "bad_gateway"), "end")).toEqual({ kind: "check_session" });
    expect(planActionError(network, "next")).toEqual({ kind: "network" });
  });

  it("reports other failures as failed, with wording per action", () => {
    expect(planActionError(err(422, "validation_error"), "answer")).toEqual({
      kind: "failed",
      text: "The server didn't accept this answer. Check its length and try again.",
    });
    expect(planActionError(err(409, "something_else"), "end")).toEqual({ kind: "failed", text: "The review didn't end." });
  });
});

describe("isLostResponse", () => {
  it("is true only when no usable response came back", () => {
    expect(isLostResponse(network)).toBe(true);
    expect(isLostResponse(err(0, "unexpected_response"))).toBe(true);
    expect(isLostResponse(err(500, "internal"))).toBe(true);
    expect(isLostResponse(err(408, "timeout"))).toBe(true);
    expect(isLostResponse(err(429, "rate_limited"))).toBe(true);
    expect(isLostResponse(err(409, "time_up"))).toBe(false);
    expect(isLostResponse(err(422, "validation_error"))).toBe(false);
  });
});

describe("lostOutcome (after an uncertain request, from a fresh GET /sessions)", () => {
  it("answer: scored when the server moved past the question", () => {
    expect(lostOutcome("answer", session({ current: null }), 5)).toBe("done");
    expect(lostOutcome("answer", session({ current: pendingQuestion(6, 40) }), 5)).toBe("done");
  });

  it("answer: not scored when the same question is still pending", () => {
    expect(lostOutcome("answer", session({ current: pendingQuestion(5) }), 5)).toBe("not_done");
  });

  it("answer: ended, or unknown when the check failed too", () => {
    expect(lostOutcome("answer", session({ status: "ended" }), 5)).toBe("ended");
    expect(lostOutcome("answer", null, 5)).toBe("unknown");
  });

  it("end: done only when the server says ended; unknown never claims either way", () => {
    expect(lostOutcome("end", session({ status: "ended" }))).toBe("done");
    expect(lostOutcome("end", session())).toBe("not_done");
    expect(lostOutcome("end", null)).toBe("unknown");
  });
});

describe("canAutoEnd", () => {
  const base = { live: true, timeUp: true, busy: false } as const;

  it("ends when time is up and nothing is on screen", () => {
    expect(canAutoEnd({ ...base, stage: "idle" })).toBe(true);
    expect(canAutoEnd({ ...base, stage: "feedback", followUp: false })).toBe(true);
  });

  it("never while a question is pending or a follow-up may be waiting", () => {
    expect(canAutoEnd({ ...base, stage: "answering" })).toBe(false);
    expect(canAutoEnd({ ...base, stage: "feedback", followUp: true })).toBe(false);
    expect(canAutoEnd({ ...base, stage: "feedback", followUp: "checking" })).toBe(false);
    expect(canAutoEnd({ ...base, stage: "feedback", followUp: "unknown" })).toBe(false);
  });

  it("never while a request is in flight, before time is up, or once the review isn't live", () => {
    expect(canAutoEnd({ ...base, busy: true, stage: "idle" })).toBe(false);
    expect(canAutoEnd({ ...base, timeUp: false, stage: "idle" })).toBe(false);
    expect(canAutoEnd({ ...base, live: false, stage: "idle" })).toBe(false);
  });
});

describe("autoEndDecision", () => {
  it("ends when the server agrees time is up and nothing is pending", () => {
    expect(autoEndDecision(session({ elapsed_s: 600 }), false)).toBe("end");
    expect(autoEndDecision(session({ elapsed_s: 10 }), true)).toBe("end");
  });

  it("keeps a question the server still has pending (a lost /next reply or a follow-up)", () => {
    expect(autoEndDecision(session({ elapsed_s: 900, current: pendingQuestion(9) }), true)).toBe("pending_question");
    expect(autoEndDecision(session({ elapsed_s: 900, current: pendingQuestion(9, 4) }), false)).toBe("pending_question");
  });

  it("waits when the page's clock ran ahead of the server's", () => {
    expect(autoEndDecision(session({ elapsed_s: 599 }), false)).toBe("not_yet");
  });

  it("does nothing more once the session has ended elsewhere", () => {
    expect(autoEndDecision(session({ status: "ended", elapsed_s: 900 }), true)).toBe("ended");
  });
});

describe("wording", () => {
  it("says answers reach the readiness report when the review ends, not before", () => {
    for (const text of [ANSWERED_ELSEWHERE, SCORED_BUT_LOST]) {
      expect(text).not.toMatch(/counts? toward/i);
      expect(text).toMatch(/once this review ends/);
    }
    expect(AUTO_ENDED).toMatch(/ended this review/);
  });

  it("never claims an uncertain /end succeeded or failed", () => {
    for (const auto of [true, false]) {
      const unknown = endFailureText(auto, "unknown");
      expect(unknown).toMatch(/can't tell whether the review ended/);
      expect(unknown).not.toMatch(/hasn't ended|has ended/);
      expect(endFailureText(auto, "not_done")).toMatch(/hasn't ended yet/);
    }
    expect(endFailureText(true, "not_done")).toMatch(/couldn't end the review automatically/);
  });
});
