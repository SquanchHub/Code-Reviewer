import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { type ApiError, toApiError } from "../api/client.ts";
import { listFeatures } from "../api/repos.ts";
import { MAX_ANSWER_CHARS, endSession, getSession, nextQuestion, submitAnswer } from "../api/sessions.ts";
import type { AnswerResult, Question, Session } from "../api/types.ts";
import { useAuth } from "../auth/context.ts";
import BandBadge from "../components/BandBadge.tsx";
import Card from "../components/Card.tsx";
import CitationChip from "../components/CitationChip.tsx";
import { type ClockSync, formatClock, useRemainingSeconds } from "./review/clock.ts";
import { clearDraft, clearSessionDrafts, readDraft, writeDraft } from "./review/drafts.ts";
import {
  ANSWERED_ELSEWHERE,
  AUTO_ENDED,
  type Action,
  type FollowUpCheck,
  SCORED_BUT_LOST,
  autoEndDecision,
  canAutoEnd,
  endFailureText,
  lostOutcome,
  planActionError,
} from "./review/flow.ts";
import { QUESTION_TYPE_LABEL } from "./review/labels.ts";
import ScoreFeedback, { type DisputeState } from "./review/ScoreFeedback.tsx";

// Screen 4 (docs/mockups/04-interview.html), /sessions/:sessionId, on A-4's session endpoints.
//
// One mutation at a time: /next, /answers and /end never overlap (a ref guards them before React
// re-renders), and the review can't be ended while a question is being drawn or scored. The
// explanation is shown only from the POST /answers response; GET /sessions never carries one.
// A reload resumes from GET /sessions/{sid}: the pending question (and a draft of the answer
// kept in sessionStorage) comes back. Scored answers are kept in memory under "Earlier answers in
// this session"; no endpoint returns them again, so they don't survive a reload. (A
// GET /sessions/{sid}/answers with each answer's feedback and open dispute is a backend dependency.)
//
// Mastery is recomputed only by /end, so scored answers reach the readiness report when the review
// ends. Once time is up and no question is pending, in flight or possibly waiting as a follow-up,
// the page checks GET /sessions and ends the review itself, at most once (see review/flow.ts).

/** The question on screen, as GET /sessions `current` or POST /next gave it. */
interface Asked {
  question: Question;
  isFollowUp: boolean;
  parentAnswerId: number | null;
  /** 1-based position in this session, for "Question 3". */
  number: number;
}

type Stage =
  | { kind: "idle" }
  | { kind: "answering"; asked: Asked }
  /**
   * Whether a follow-up is waiting. The answer response doesn't say, so a GET /sessions after
   * scoring checks: "checking" until it answers, "unknown" if it kept failing.
   */
  | { kind: "feedback"; asked: Asked; answerText: string; result: AnswerResult; followUp: FollowUpCheck };

/** A scored answer, as POST /answers returned it. Only this page has it (see M2 in the S-6 review). */
interface Scored {
  asked: Asked;
  answerText: string;
  result: AnswerResult;
}

/** Tries of the follow-up check after scoring (the first, then after 1 s and 2 s). */
const FOLLOW_UP_CHECKS = 3;

type Notice =
  | { kind: "outage"; retry: Action }
  | { kind: "network"; retry: Action }
  /** /end failed or may have failed; `text` says which (endFailureText). */
  | { kind: "end"; text: string }
  | { kind: "info"; text: string }
  | { kind: "error"; text: string; error: ApiError };

type LoadState =
  | { status: "loading" }
  | { status: "error"; error: ApiError }
  | { status: "live" }
  /** Ended before this page loaded, or elsewhere: no feedback to show. */
  | { status: "ended" }
  /** Ended automatically while this page was open: its feedback and disputes stay on screen. */
  | { status: "closed" };

/** The automatic end: "armed" until tried; "sent" once /end went out (never again); "off" after a failed check. */
type AutoEnd = "armed" | "checking" | "sent" | "off";

export default function MockReview() {
  const { sessionId } = useParams();
  const id = Number(sessionId);
  if (!Number.isInteger(id) || id <= 0) {
    return (
      <Card role="alert" title="Review not found">
        <p className="muted">“{sessionId}” isn't a review link.</p>
      </Card>
    );
  }
  // Keyed so another session never sees this one's state, timers or late responses.
  return <ReviewSession key={id} sessionId={id} />;
}

function ReviewSession({ sessionId }: { sessionId: number }) {
  const navigate = useNavigate();
  const auth = useAuth();
  // RequireAuth sits above every review, so a user is signed in; drafts are keyed by their id.
  const userId = auth.status === "authenticated" ? auth.user.id : 0;
  const ids = { answer: useId(), answerHelp: useId(), answerError: useId(), endNote: useId() };

  const [load, setLoad] = useState<LoadState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);
  const [repoId, setRepoId] = useState<number | null>(null);
  const [budgetS, setBudgetS] = useState<number | null>(null);
  const [sync, setSync] = useState<ClockSync | null>(null);
  const [answered, setAnswered] = useState(0);
  const [stage, setStage] = useState<Stage>({ kind: "idle" });
  const [pending, setPending] = useState<Action | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [draft, setDraft] = useState("");
  const [draftError, setDraftError] = useState<string | null>(null);
  const [serverTimeUp, setServerTimeUp] = useState(false);
  const [exhausted, setExhausted] = useState(false);
  const [confirmEnd, setConfirmEnd] = useState(false);
  const [featureNames, setFeatureNames] = useState<Map<number, string>>(new Map());
  const [announcement, setAnnouncement] = useState("");
  const [history, setHistory] = useState<Scored[]>([]);
  const [disputes, setDisputes] = useState<Map<number, DisputeState>>(new Map());

  // Refs read by async handlers, which outlive the render that started them.
  const busy = useRef<Action | null>(null);
  const alive = useRef(true);
  const answeredRef = useRef(0);
  const syncSeq = useRef(0);
  const autoEnd = useRef<AutoEnd>("armed");
  // Read by the automatic end, which decides after an await.
  const stageRef = useRef(stage);
  stageRef.current = stage;
  const serverTimeUpRef = useRef(serverTimeUp);
  serverTimeUpRef.current = serverTimeUp;
  const questionRef = useRef<HTMLHeadingElement>(null);
  const feedbackRef = useRef<HTMLHeadingElement>(null);
  const answerRef = useRef<HTMLTextAreaElement>(null);

  const remaining = useRemainingSeconds(budgetS, sync, load.status === "live");
  const timeUp = serverTimeUp || remaining === 0;

  const applySession = useCallback((s: Session) => {
    setRepoId(s.repo_id);
    setBudgetS(s.time_budget_min * 60);
    setSync({ elapsedS: s.elapsed_s, at: performance.now() });
    answeredRef.current = s.answered;
    setAnswered(s.answered);
    if (s.status === "ended") {
      clearSessionDrafts(userId, sessionId);
      setLoad((l) => (l.status === "closed" ? l : { status: "ended" }));
    }
  }, [userId, sessionId]);

  /** GET /sessions/{sid} to resync the clock, the count and the status. Null if it failed or was superseded. */
  const resync = useCallback(async (): Promise<Session | null> => {
    const seq = ++syncSeq.current;
    try {
      const s = await getSession(sessionId);
      if (!alive.current || seq !== syncSeq.current) return null;
      applySession(s);
      return s;
    } catch (err) {
      const error = toApiError(err);
      if (alive.current && error.status === 404) setLoad({ status: "error", error });
      return null;
    }
  }, [sessionId, applySession]);

  const showAsked = useCallback(
    (asked: Asked) => {
      setStage({ kind: "answering", asked });
      setDraft(readDraft(userId, sessionId, asked.question.id));
      setDraftError(null);
      setAnnouncement(`Question ${asked.number}${asked.isFollowUp ? ", a follow-up" : ""}: ${asked.question.text}`);
    },
    [userId, sessionId],
  );

  // ---- Actions (each guarded by `busy`) ----

  const ask = async () => {
    if (busy.current) return;
    busy.current = "next";
    setPending("next");
    setNotice(null);
    setConfirmEnd(false);
    try {
      const next = await nextQuestion(sessionId);
      if (!alive.current) return;
      showAsked({
        question: next.question,
        isFollowUp: next.is_follow_up,
        parentAnswerId: next.parent_answer_id,
        number: answeredRef.current + 1,
      });
    } catch (err) {
      if (alive.current) await onActionError(toApiError(err), "next");
    } finally {
      if (alive.current) {
        busy.current = null;
        setPending(null);
      }
    }
  };
  // The load effect draws the first question through this, so it needn't re-run on every render.
  const askRef = useRef(ask);
  askRef.current = ask;

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (busy.current || stage.kind !== "answering") return;
    const { asked } = stage;
    const text = draft;
    if (text.trim().length === 0) {
      setDraftError("Write an answer before you submit it.");
      answerRef.current?.focus();
      return;
    }
    busy.current = "answer";
    setPending("answer");
    setNotice(null);
    setConfirmEnd(false);
    let result: AnswerResult;
    try {
      result = await submitAnswer(sessionId, {
        question_id: asked.question.id,
        text,
        ...(asked.parentAnswerId !== null ? { parent_answer_id: asked.parentAnswerId } : {}),
      });
    } catch (err) {
      if (alive.current) await onActionError(toApiError(err), "answer", asked);
      return;
    } finally {
      if (alive.current) {
        busy.current = null;
        setPending(null);
      }
    }
    if (!alive.current) return;
    clearDraft(userId, sessionId, asked.question.id);
    answeredRef.current += 1;
    setAnswered(answeredRef.current);
    setHistory((h) => [...h, { asked, answerText: text, result }]);
    setStage({ kind: "feedback", asked, answerText: text, result, followUp: "checking" });
    setAnnouncement(result.band === null ? "Your answer was not scored." : `Scored ${result.band.replace("_", " ")}.`);

    // The response doesn't say whether a follow-up was queued; the session's pending question does.
    // A failed check is retried; if it keeps failing, "Continue" asks /next, which returns any
    // pending follow-up (even after time is up).
    const settle = (followUp: FollowUpCheck) =>
      setStage((st) => (st.kind === "feedback" && st.result.answer_id === result.answer_id ? { ...st, followUp } : st));
    for (let i = 0; i < FOLLOW_UP_CHECKS && alive.current; i++) {
      if (i > 0) await wait(1000 * 2 ** (i - 1));
      const s = await resync();
      if (s !== null) {
        settle(s.current?.parent_answer_id === result.answer_id);
        return;
      }
    }
    settle("unknown");
  };

  /** The "End review" button: /end, then the readiness report. */
  const end = async () => {
    if (busy.current) return;
    busy.current = "end";
    setPending("end");
    setNotice(null);
    try {
      const ended = await endSession(sessionId);
      if (!alive.current) return;
      onEnded(ended.repo_id, false);
    } catch (err) {
      if (alive.current) await onActionError(toApiError(err), "end");
    } finally {
      if (alive.current) {
        busy.current = null;
        setPending(null);
      }
    }
  };

  /**
   * Time is up and nothing is pending on this page: ask the server, then /end at most once. A
   * question the server still has pending (a lost /next reply, a follow-up) is shown, not ended.
   */
  const autoEndReview = async () => {
    if (busy.current || autoEnd.current !== "armed") return;
    busy.current = "end";
    autoEnd.current = "checking";
    setPending("end");
    try {
      const s = await resync();
      if (!alive.current) return;
      const decision = s === null ? null : autoEndDecision(s, serverTimeUpRef.current);
      if (s === null || decision === null) {
        // GET failed (or was superseded): don't end blind, and don't loop. The End button still works.
        autoEnd.current = "off";
        setNotice({ kind: "end", text: endFailureText(true, "not_done") });
        return;
      }
      if (decision === "ended") return; // applySession already shows the ended review.
      if (decision !== "end") {
        // Not ended: a question is pending, or the clock was ahead (the resync just corrected it).
        autoEnd.current = "armed";
        if (decision === "pending_question") showServerQuestion(s);
        return;
      }
      autoEnd.current = "sent";
      setAnnouncement("Time's up. Ending the review…");
      try {
        const ended = await endSession(sessionId);
        if (alive.current) onEnded(ended.repo_id, true);
      } catch (err) {
        if (alive.current) await onActionError(toApiError(err), "end", undefined, true);
      }
    } finally {
      if (alive.current) {
        busy.current = null;
        setPending(null);
      }
    }
  };

  /** /end worked (or a resync showed it had). Manual: go to the report. Automatic: stay, so feedback can still be read and disputed. */
  function onEnded(endedRepoId: number, auto: boolean) {
    clearSessionDrafts(userId, sessionId);
    if (!auto) {
      navigate(`/repos/${endedRepoId}/report`, { replace: true });
      return;
    }
    setRepoId(endedRepoId);
    setConfirmEnd(false);
    setNotice((n) => (n?.kind === "info" ? n : null));
    setLoad({ status: "closed" });
    setAnnouncement(AUTO_ENDED);
  }

  /** The server has a pending question the page isn't showing: a follow-up to the answer on screen, or another. */
  function showServerQuestion(s: Session) {
    const st = stageRef.current;
    if (st.kind === "feedback" && s.current?.parent_answer_id === st.result.answer_id) {
      setStage({ ...st, followUp: true });
    } else if (st.kind !== "answering") {
      adoptServerQuestion(s);
    }
  }

  async function onActionError(error: ApiError, action: Action, asked?: Asked, auto = false): Promise<void> {
    const plan = planActionError(error, action);
    switch (plan.kind) {
      case "ignore":
        return;
      case "not_found":
        setLoad({ status: "error", error });
        return;
      case "outage":
        setNotice({ kind: "outage", retry: action });
        return;
      case "session_ended":
        clearSessionDrafts(userId, sessionId);
        await resync();
        setLoad({ status: "ended" });
        return;
      case "time_up":
        // /next returns a pending question before checking the time, so nothing is pending.
        setServerTimeUp(true);
        setStage((st) => (st.kind === "feedback" ? { ...st, followUp: false } : st));
        void resync();
        return;
      case "exhausted":
        setExhausted(true);
        return;
      case "not_current": {
        const s = await resync();
        if (s === null || s.status === "ended") return;
        adoptServerQuestion(s, asked);
        setNotice({ kind: "info", text: ANSWERED_ELSEWHERE });
        return;
      }
      case "network":
        setNotice({ kind: "network", retry: action });
        return;
      case "failed":
        setNotice({ kind: "error", text: plan.text, error });
        return;
      case "check_session":
        break;
    }
    // No usable response: the request may have reached the server. The session tells us.
    const s = await resync();
    if (!alive.current) return;
    if (action === "end") {
      const outcome = lostOutcome("end", s);
      if (outcome === "done" && s !== null) onEnded(s.repo_id, auto);
      else setNotice({ kind: "end", text: endFailureText(auto, outcome === "unknown" ? "unknown" : "not_done") });
      return;
    }
    const outcome = action === "answer" && asked ? lostOutcome("answer", s, asked.question.id) : "unknown";
    if (outcome === "ended") return; // applySession already shows the ended review.
    if (outcome === "done" && s !== null) {
      adoptServerQuestion(s, asked);
      setNotice({ kind: "info", text: SCORED_BUT_LOST });
      return;
    }
    setNotice({ kind: "network", retry: action });
  }

  /** Show the server's pending question (or none) after the page fell out of step with it. */
  function adoptServerQuestion(s: Session, previous?: Asked) {
    const current = s.current?.question.id ?? null;
    if (previous && previous.question.id === current) return; // Same question: keep the typed answer.
    // The page's question was answered elsewhere; its draft can never be submitted.
    if (previous) clearDraft(userId, sessionId, previous.question.id);
    if (s.current === null) {
      setStage({ kind: "idle" });
      return;
    }
    const { question, parent_answer_id } = s.current;
    showAsked({ question, isFollowUp: parent_answer_id !== null, parentAnswerId: parent_answer_id, number: s.answered + 1 });
  }

  const recordDispute = (answerId: number, outcome: DisputeState) =>
    setDisputes((d) => new Map(d).set(answerId, outcome));

  const retry = (action: Action) => {
    if (action === "next") void ask();
    else if (action === "answer") void submit();
    else void end();
  };

  // ---- Load and resume ----

  useEffect(() => {
    alive.current = true;
    const controller = new AbortController();
    setLoad({ status: "loading" });
    getSession(sessionId, controller.signal).then(
      (s) => {
        if (controller.signal.aborted) return;
        applySession(s);
        if (s.status === "ended") return;
        setLoad({ status: "live" });
        if (s.current) {
          const { question, parent_answer_id } = s.current;
          showAsked({ question, isFollowUp: parent_answer_id !== null, parentAnswerId: parent_answer_id, number: s.answered + 1 });
        } else if (s.answered === 0 && s.elapsed_s < s.time_budget_min * 60) {
          // A fresh session: draw the first question straight away.
          void askRef.current();
        }
      },
      (err: unknown) => {
        if (!controller.signal.aborted) setLoad({ status: "error", error: toApiError(err) });
      },
    );
    return () => {
      alive.current = false;
      controller.abort();
    };
  }, [sessionId, attempt, applySession, showAsked]);

  // Feature names for the header (best effort; the review works without them).
  useEffect(() => {
    if (repoId === null) return;
    const controller = new AbortController();
    listFeatures(repoId, controller.signal).then(
      (features) => setFeatureNames(new Map(features.map((f) => [f.id, f.name ?? f.entry.label]))),
      () => undefined,
    );
    return () => controller.abort();
  }, [repoId]);

  // A laptop that slept or a background tab can drift; resync the clock when the page is shown again.
  useEffect(() => {
    if (load.status !== "live") return;
    const onVisible = () => {
      if (document.visibilityState === "visible" && busy.current === null) void resync();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [load.status, resync]);

  // Move focus to what just appeared: a new question, or the score of the answer just submitted.
  const focusKey =
    stage.kind === "answering" ? `q${stage.asked.question.id}` : stage.kind === "feedback" ? `f${stage.result.answer_id}` : "";
  useEffect(() => {
    if (focusKey.startsWith("q")) questionRef.current?.focus();
    else if (focusKey.startsWith("f")) feedbackRef.current?.focus();
  }, [focusKey]);

  // Spoken once each: a minute left, and time up.
  const lastMinute = remaining !== null && remaining > 0 && remaining <= 60;
  useEffect(() => {
    if (lastMinute) setAnnouncement("One minute left in this review.");
  }, [lastMinute]);
  const questionOnScreen = stage.kind === "answering";
  useEffect(() => {
    if (timeUp && load.status === "live") {
      setAnnouncement(questionOnScreen ? "Time's up. You can finish the question on screen, then end the review." : "Time's up.");
    }
    // Only when time runs out (or the page loads with it gone), not on every later question.
  }, [timeUp, load.status]);

  // End the review once time is up and nothing is pending (checked again on the server first).
  const autoEndReady = canAutoEnd({
    live: load.status === "live",
    timeUp,
    busy: pending !== null,
    stage: stage.kind,
    followUp: stage.kind === "feedback" ? stage.followUp : undefined,
  });
  const autoEndRef = useRef(autoEndReview);
  autoEndRef.current = autoEndReview;
  useEffect(() => {
    if (autoEndReady) void autoEndRef.current();
  }, [autoEndReady]);

  // ---- Render ----

  if (load.status === "loading") {
    return (
      <p className="muted" role="status">
        Loading your review…
      </p>
    );
  }

  if (load.status === "error") {
    const notFound = load.error.status === 404;
    return (
      <Card role="alert" title={notFound ? "Review not found" : "This review didn't load"}>
        <p className="muted">
          {notFound
            ? "It may belong to another account, or the link is wrong."
            : load.error.code === "network_error"
              ? "Viva couldn't reach the server. Your progress is saved; try again in a moment."
              : "Something went wrong on our side. Your progress is saved; try again in a moment."}
        </p>
        <p className="muted error-detail">
          {load.error.detail} <code>({load.error.code})</code>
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

  if (load.status === "ended") {
    return (
      <>
        <h1 className="page-title">Mock review</h1>
        <Card title="This review has ended" role="status">
          <p className="muted">
            You answered {plural(answered, "question")}. The readiness report shows your bands per feature and what to
            practise next. Feedback on individual answers can't be shown again once a review has ended.
          </p>
          {repoId !== null && (
            <div className="button-row">
              <Link className="btn" to={`/repos/${repoId}/report`}>
                See the readiness report
              </Link>
              <Link className="btn ghost" to={`/repos/${repoId}/practice`}>
                Start another review
              </Link>
            </div>
          )}
        </Card>
      </>
    );
  }

  const asked = stage.kind === "idle" ? null : stage.asked;
  const featureName = asked ? featureNames.get(asked.question.feature_id) : undefined;
  // A pending question (including a follow-up) can still be answered after the budget runs out;
  // only drawing a new one is refused (409 time_up).
  const canAskNew = !timeUp && !exhausted;
  const followUpWaiting = stage.kind === "feedback" && stage.followUp === true;
  // Not known to be absent: still checking, or the check failed. /next returns it if it exists.
  const followUpMaybe = stage.kind === "feedback" && stage.followUp !== false;
  // Every scored answer except the one whose feedback is on screen right now.
  const earlier = history.filter((h) => stage.kind !== "feedback" || h.result.answer_id !== stage.result.answer_id);
  // Answers the server counted that this page never got a result for (reload, lost response).
  const unseen = Math.max(0, answered - history.length);
  const unanswered = stage.kind === "answering";
  const answering = pending === "answer";
  // Ended automatically on this page: feedback and disputes stay, the review controls go.
  const closed = load.status === "closed";

  return (
    <>
      <p className="sr-only" role="status" aria-live="polite">
        {announcement}
      </p>

      <div className="row page-title review-head">
        <h1>Mock review</h1>
        <p className="muted review-meta">
          <span className={`timer${timeUp ? " timer-up" : lastMinute ? " timer-low" : ""}`}>
            <span aria-hidden="true">⏱ </span>
            {timeUp ? "Time's up" : remaining === null ? "" : `${formatClock(remaining)} left`}
          </span>
          <span aria-hidden="true"> · </span>
          {plural(answered, "answer")} completed
          {featureName && (
            <>
              <span aria-hidden="true"> · </span>feature: {featureName}
            </>
          )}
        </p>
      </div>

      {notice && <NoticeBanner notice={notice} disabled={pending !== null} onRetry={retry} onDismiss={() => setNotice(null)} />}

      {closed && (
        <div className="banner banner-info">
          <p>
            <strong>This review has ended.</strong> {AUTO_ENDED}
          </p>
          {repoId !== null && (
            <Link className="btn" to={`/repos/${repoId}/report`}>
              See the readiness report
            </Link>
          )}
        </div>
      )}

      {stage.kind === "idle" && !closed && (
        <Card>
          {pending === "next" ? (
            <p className="muted" role="status">
              <span className="spinner" aria-hidden="true" /> The reviewer is choosing a question…
            </p>
          ) : pending === "end" && timeUp ? (
            <p className="muted">
              <span className="spinner" aria-hidden="true" /> Time's up. Ending the review…
            </p>
          ) : exhausted ? (
            <>
              <h2>No more questions</h2>
              <p className="muted">
                You've been asked every question Viva has for this review. End it to see your readiness report.
              </p>
            </>
          ) : timeUp ? (
            <>
              <h2>Time's up</h2>
              <p className="muted">Your time budget is used up. End the review to update your readiness report.</p>
            </>
          ) : (
            <>
              <h2>{answered === 0 ? "Ready when you are" : "Ready for the next question"}</h2>
              <p className="muted">
                {answered === 0
                  ? "The reviewer asks one question at a time. Answer in your own words before you see any explanation."
                  : history.length > 0
                    ? "Your scored answers so far are listed below."
                    : "Draw the next question when you're ready."}
              </p>
              <div className="button-row">
                <button type="button" className="btn" disabled={pending !== null} onClick={() => void ask()}>
                  {answered === 0 ? "Ask the first question" : "Next question"}
                </button>
              </div>
            </>
          )}
        </Card>
      )}

      {asked && (
        <Card className={asked.isFollowUp ? "question-card follow-up" : "question-card"}>
          <p className="question-tags">
            <span className="muted">Question {asked.number}</span>
            {asked.isFollowUp && <span className="pill follow-up-pill">Follow-up to your last answer</span>}
            <span className="pill qtype">
              <span className="sr-only">Question type: </span>
              {QUESTION_TYPE_LABEL[asked.question.type]}
            </span>
          </p>
          <h2 ref={questionRef} tabIndex={-1} className="question-text">
            {asked.question.text}
          </h2>
          <p className="question-cite">
            <span className="muted">About </span>
            {repoId !== null && <CitationChip cite={asked.question.cite} repoId={repoId} />}
          </p>

          {stage.kind === "answering" && (
            <form onSubmit={(event) => void submit(event)} noValidate className="answer-form">
              <label htmlFor={ids.answer} className="field-label">
                Your answer
              </label>
              <textarea
                ref={answerRef}
                id={ids.answer}
                rows={6}
                maxLength={MAX_ANSWER_CHARS}
                value={draft}
                readOnly={answering}
                aria-busy={answering || undefined}
                aria-invalid={draftError !== null || undefined}
                aria-describedby={draftError ? `${ids.answerError} ${ids.answerHelp}` : ids.answerHelp}
                onChange={(event) => {
                  setDraft(event.target.value);
                  setDraftError(null);
                  writeDraft(userId, sessionId, asked.question.id, event.target.value);
                }}
                onKeyDown={(event: KeyboardEvent<HTMLTextAreaElement>) => {
                  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) void submit(event);
                }}
              />
              {draftError && (
                <p id={ids.answerError} className="field-error" role="alert">
                  {draftError}
                </p>
              )}
              <p id={ids.answerHelp} className="field-note muted">
                {draft.length} / {MAX_ANSWER_CHARS} characters · Ctrl+Enter (⌘+Enter) submits.
                {timeUp && " Time's up, but you can still submit this answer."}
              </p>
              <div className="button-row">
                <button type="submit" className="btn" disabled={pending !== null}>
                  {answering ? "Scoring…" : "Submit answer"}
                </button>
              </div>
              {answering && (
                <p className="muted scoring-note" role="status">
                  <span className="spinner" aria-hidden="true" /> The reviewer is scoring your answer. This can take up
                  to a minute; your answer is saved here meanwhile.
                </p>
              )}
            </form>
          )}

          {stage.kind === "feedback" && (
            <>
              <div className="your-answer">
                <p className="muted">Your answer:</p>
                <p className="answer-text">{stage.answerText}</p>
              </div>
              {repoId !== null && (
                <ScoreFeedback
                  ref={feedbackRef}
                  repoId={repoId}
                  result={stage.result}
                  disputed={disputes.get(stage.result.answer_id) ?? null}
                  onDisputed={(outcome) => recordDispute(stage.result.answer_id, outcome)}
                />
              )}
              <div className="button-row">
                {!closed && (followUpMaybe || canAskNew) && (
                  <button type="button" className="btn" disabled={pending !== null} onClick={() => void ask()}>
                    {pending === "next"
                      ? "Loading the question…"
                      : followUpWaiting
                        ? "Answer the follow-up →"
                        : canAskNew
                          ? "Next question →"
                          : "Continue →"}
                  </button>
                )}
              </div>
              {stage.followUp === "unknown" && (
                <p className="muted follow-up-unknown" role="status">
                  Viva couldn't check whether a follow-up question is waiting.{" "}
                  {canAskNew ? "Next question" : "Continue"} asks again and shows it if there is one.
                </p>
              )}
              {stage.followUp === false && exhausted && !closed && (
                <p className="muted">That was the last question Viva has for this review.</p>
              )}
              {stage.followUp === false && !exhausted && timeUp && !closed && (
                <p className="muted">Time's up. End the review to update your readiness report.</p>
              )}
            </>
          )}
        </Card>
      )}

      {!closed && (
        <div className="review-footer">
          {confirmEnd ? (
            <div className="confirm-end" role="group" aria-label="Confirm ending the review">
              <p>End now? The question on screen hasn't been answered, so it won't be scored.</p>
              <div className="button-row">
                <button type="button" className="btn" disabled={pending !== null} onClick={() => void end()}>
                  End review
                </button>
                <button type="button" className="btn ghost" onClick={() => setConfirmEnd(false)}>
                  Keep going
                </button>
              </div>
            </div>
          ) : (
            <button
              type="button"
              className={timeUp || exhausted ? "btn" : "btn ghost"}
              disabled={pending !== null}
              aria-describedby={pending === "next" || pending === "answer" ? ids.endNote : undefined}
              onClick={() => (unanswered ? setConfirmEnd(true) : void end())}
            >
              {pending === "end" ? "Ending…" : "End review → readiness report"}
            </button>
          )}
          {(pending === "next" || pending === "answer") && (
            <p id={ids.endNote} className="muted">
              You can end the review once the reviewer has finished.
            </p>
          )}
        </div>
      )}

      {(earlier.length > 0 || unseen > 0) && (
        <EarlierAnswers
          repoId={repoId}
          earlier={earlier}
          unseen={unseen}
          ended={closed}
          disputes={disputes}
          onDisputed={recordDispute}
        />
      )}
    </>
  );
}

/** Scored answers kept on this page, each with its feedback and dispute button (S-6 review M2). */
function EarlierAnswers({
  repoId,
  earlier,
  unseen,
  ended,
  disputes,
  onDisputed,
}: {
  repoId: number | null;
  earlier: Scored[];
  unseen: number;
  /** The review has ended, so the readiness report already includes these answers. */
  ended: boolean;
  disputes: Map<number, DisputeState>;
  onDisputed: (answerId: number, outcome: DisputeState) => void;
}) {
  const headingId = useId();
  return (
    <section className="card earlier-answers" aria-labelledby={headingId}>
      <h2 id={headingId}>Earlier answers in this session</h2>
      <p className="muted">
        Open an answer to see its band, evidence and explanation, or to dispute its score. This list lives on this
        page only: Viva can't load it again after a reload or once you leave, so dispute a score before you go.
      </p>
      {unseen > 0 && (
        <p className="muted earlier-unseen">
          {unseen === 1 ? "1 answer" : `${unseen} answers`} from this session can't be shown here, because{" "}
          {unseen === 1 ? "it was" : "they were"} scored before this page was reloaded or the result didn't reach
          this page. {unseen === 1 ? "It is saved" : "They are saved"}
          {ended
            ? " and included in your readiness report."
            : `, and your readiness report includes ${unseen === 1 ? "it" : "them"} once this review ends.`}
        </p>
      )}
      {earlier.length > 0 && (
        <ol className="earlier-list">
          {earlier.map(({ asked, answerText, result }) => (
            <li key={result.answer_id}>
              <details>
                <summary>
                  <span className="earlier-summary">
                    Question {asked.number}
                    {asked.isFollowUp && " (follow-up)"} <BandBadge band={result.band} />
                  </span>
                  <span className="earlier-question">{asked.question.text}</span>
                </summary>
                <div className="your-answer">
                  <p className="muted">Your answer:</p>
                  <p className="answer-text">{answerText}</p>
                </div>
                {repoId !== null && (
                  <ScoreFeedback
                    repoId={repoId}
                    result={result}
                    disputed={disputes.get(result.answer_id) ?? null}
                    onDisputed={(outcome) => onDisputed(result.answer_id, outcome)}
                  />
                )}
              </details>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function NoticeBanner({
  notice,
  disabled,
  onRetry,
  onDismiss,
}: {
  notice: Notice;
  disabled: boolean;
  onRetry: (action: Action) => void;
  onDismiss: () => void;
}) {
  if (notice.kind === "info") {
    return (
      <div className="banner banner-info" role="status">
        <p>{notice.text}</p>
        <button type="button" className="btn ghost small" onClick={onDismiss}>
          Dismiss
        </button>
      </div>
    );
  }
  if (notice.kind === "end") {
    return (
      <div className="banner banner-warn" role="alert">
        <p>{notice.text}</p>
        <button type="button" className="btn small" disabled={disabled} onClick={() => onRetry("end")}>
          End review
        </button>
      </div>
    );
  }
  if (notice.kind === "error") {
    return (
      <div className="banner banner-error" role="alert">
        <p>
          {notice.text}{" "}
          <span className="muted">
            {notice.error.detail} <code>({notice.error.code})</code>
          </span>
        </p>
        <button type="button" className="btn ghost small" onClick={onDismiss}>
          Dismiss
        </button>
      </div>
    );
  }
  const text =
    notice.kind === "outage"
      ? "Reviewer is unavailable; your progress is saved."
      : "Viva couldn't reach the server. Your progress is saved.";
  const hint =
    notice.retry === "answer"
      ? " Your answer is still here."
      : notice.retry === "next"
        ? ""
        : " The review hasn't ended yet.";
  return (
    <div className="banner banner-warn" role="alert">
      <p>
        <strong>{text}</strong>
        {hint} Try again in a moment.
      </p>
      <button type="button" className="btn small" disabled={disabled} onClick={() => onRetry(notice.retry)}>
        {notice.retry === "answer" ? "Resubmit answer" : notice.retry === "next" ? "Try again" : "End review again"}
      </button>
    </div>
  );
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}
