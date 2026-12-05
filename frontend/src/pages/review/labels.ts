import type { QuestionType } from "../../api/types.ts";

/** Question types (spec "Changes from the proposal": why, what-if, trade-off, change; trace is stretch). */
export const QUESTION_TYPE_LABEL: Record<QuestionType, string> = {
  why: "Why",
  what_if: "What if",
  tradeoff: "Trade-off",
  change: "How would you change it",
  trace: "Trace",
};
