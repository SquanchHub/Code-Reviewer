import type { Band } from "../api/types.ts";

// Labels and pill classes for mastery bands (mock-up `.pill.strong|partial|weak|notyet`).
export const BAND_LABEL: Record<Band, string> = {
  strong: "strong",
  partial: "partial",
  weak: "weak",
  not_yet: "not yet",
};

export const BAND_CLASS: Record<Band, string> = {
  strong: "strong",
  partial: "partial",
  weak: "weak",
  not_yet: "notyet",
};

/** An answer with `band: null` failed the scoring checks and was not scored (workplan F6). */
export const NOT_SCORED_LABEL = "not scored";
