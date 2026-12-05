// TEMPORARY fake GET /api/repos data (workplan S-3: "screen 2 against fake JSON").
// Not imported by the app: the page always calls the real endpoint. This is for a local mock
// API while Ben's B-3 and the auth endpoints are not on main yet. Delete once B-3 lands.

import type { RepoSummary } from "../types.ts";

export const FAKE_REPOS: RepoSummary[] = [
  {
    id: 3,
    name: "p4-study-buddy",
    course: { id: 1, code: "CS639", term: "Fall 2026" },
    status: "parsing",
    file_count: 51,
    feature_count: 0,
    session_count: 0,
    uploaded_at: "2026-12-02T18:40:00Z",
    band_counts: { strong: 0, partial: 0, weak: 0, not_yet: 0 },
  },
  {
    id: 1,
    name: "p3-recipe-planner",
    course: { id: 1, code: "CS639", term: "Fall 2026" },
    status: "ready",
    file_count: 38,
    feature_count: 4,
    session_count: 2,
    uploaded_at: "2026-11-14T16:05:00Z",
    band_counts: { strong: 5, partial: 3, weak: 4, not_yet: 6 },
  },
  {
    id: 2,
    name: "p2-chat-app",
    course: { id: 1, code: "CS639", term: "Fall 2026" },
    status: "ready",
    file_count: 24,
    feature_count: 3,
    session_count: 4,
    uploaded_at: "2026-11-09T20:30:00Z",
    band_counts: { strong: 9, partial: 2, weak: 1, not_yet: 1 },
  },
  {
    id: 4,
    name: "p1-weather-cli",
    course: { id: 2, code: "CS540", term: "Fall 2026" },
    status: "ready",
    file_count: 12,
    feature_count: 2,
    session_count: 0,
    uploaded_at: "2026-11-02T09:00:00Z",
    band_counts: { strong: 0, partial: 0, weak: 0, not_yet: 7 },
  },
  {
    id: 5,
    name: "p1-weather-cli-old",
    course: { id: 2, code: "CS540", term: "Fall 2026" },
    status: "failed",
    file_count: 0,
    feature_count: 0,
    session_count: 0,
    uploaded_at: "2026-11-01T12:00:00Z",
    band_counts: { strong: 0, partial: 0, weak: 0, not_yet: 0 },
  },
];
