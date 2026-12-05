// Response shapes from docs/workplan.md §4.4 (working contract; FastAPI's /docs is the final truth).
// Backend owners update this file in the same MR when they change a shape (workplan §7).

// ---- Enums (docs/spec.md "Data model") ----

export type Role = "student" | "instructor" | "admin";
export type CourseRole = "student" | "instructor";

/** Mastery band. There is deliberately no numeric score or readiness percentage. */
export type Band = "strong" | "partial" | "weak" | "not_yet";
export const BANDS: readonly Band[] = ["strong", "partial", "weak", "not_yet"];

export type BandCounts = Record<Band, number>;

export type RepoStatus = "queued" | "scrubbing" | "parsing" | "ready" | "failed";
export type SessionStatus = "active" | "ended";
export type QuestionType = "why" | "what_if" | "tradeoff" | "change" | "trace";
export type SymbolKind = "function" | "method" | "class";
export type EntryKind = "route" | "main" | "cli";

// ---- Shared pieces ----

/** A file:line range that the backend has verified resolves. */
export interface Citation {
  file_id: number;
  path: string;
  start: number;
  end: number;
}

// ---- GET /api/me ----

export interface MeCourse {
  id: number;
  code: string;
  term: string;
  name: string;
  course_role: CourseRole;
}

export interface Me {
  id: number;
  username: string;
  role: Role;
  display_name: string;
  share_with_instructor: boolean;
  courses: MeCourse[];
}

// ---- Repos ----

export interface RepoCourse {
  id: number;
  code: string;
  term: string;
}

/** GET /api/repos item. */
export interface RepoSummary {
  id: number;
  name: string;
  course: RepoCourse;
  status: RepoStatus;
  file_count: number;
  feature_count: number;
  session_count: number;
  uploaded_at: string;
  band_counts: BandCounts;
}

/** POST /api/repos (multipart: course_id, file) → 202. */
export interface RepoCreated {
  id: number;
  status: "queued";
}

/** `repos.error` (workplan F5). Null until the worker first writes it (a `queued` repo). */
export interface RepoError {
  fatal: string | null;
  parse_errors: { path: string; message: string }[];
}

export interface ScrubEntry {
  path: string;
  redaction_count: number;
}

/** GET /api/repos/{id}. */
export interface RepoDetail {
  id: number;
  name: string;
  status: RepoStatus;
  error: RepoError | null;
  file_count: number;
  scrub: ScrubEntry[];
}

/** GET /api/repos/{id}/files/{fid}?start&end. */
export interface FileLines {
  file_id: number;
  path: string;
  start: number;
  end: number;
  lines: string[];
}

// ---- Features and graph ----

export interface FeatureEntry {
  symbol_id: number;
  qualname: string;
  entry_kind: EntryKind;
  path: string;
  line: number;
  label: string;
}

/** GET /api/repos/{id}/features item. `name` is null while model naming is pending. */
export interface FeatureSummary {
  id: number;
  name: string | null;
  entry: FeatureEntry;
  node_count: number;
}

export interface GraphNode {
  id: number;
  qualname: string;
  label: string;
  kind: SymbolKind;
  file_id: number;
  path: string;
  start_line: number;
  end_line: number;
  is_entry_point: boolean;
  band: Band;
}

/** `target: null` is an unresolved call, drawn dashed to a ghost node labelled `callee_text`. */
export interface GraphEdge {
  id: number;
  source: number;
  target: number | null;
  callee_text: string;
  resolved: boolean;
  call_line: number;
}

/** GET /api/repos/{id}/features/{fid}/graph. `summary` is null until the student has attempted (F3). */
export interface FeatureGraph {
  feature: { id: number; name: string | null; summary: string | null };
  nodes: GraphNode[];
  edges: GraphEdge[];
}

// ---- Review sessions ----

export interface Question {
  id: number;
  type: QuestionType;
  text: string;
  feature_id: number;
  cite: Citation;
}

/** POST /api/repos/{id}/sessions body. */
export interface StartSessionRequest {
  time_budget_min: number;
  feature_id?: number;
}

/** GET /api/sessions/{sid}, also returned by POST /api/repos/{id}/sessions. */
export interface Session {
  id: number;
  repo_id: number;
  status: SessionStatus;
  time_budget_min: number;
  started_at: string;
  elapsed_s: number;
  answered: number;
  current: { question: Question; parent_answer_id: number | null } | null;
}

/** POST /api/sessions/{sid}/next. */
export interface NextQuestion {
  question: Question;
  is_follow_up: boolean;
  parent_answer_id: number | null;
}

/** POST /api/sessions/{sid}/answers body. */
export interface SubmitAnswerRequest {
  question_id: number;
  text: string;
  parent_answer_id?: number;
}

/** POST /api/sessions/{sid}/answers. `band: null` means "not scored" (F6). */
export interface AnswerResult {
  answer_id: number;
  band: Band | null;
  evidence_quote: string | null;
  evidence_cite: Citation | null;
  explanation: string;
}

/** POST /api/sessions/{sid}/end. */
export interface SessionEnded {
  repo_id: number;
  status: "ended";
}

/** POST /api/answers/{aid}/flag body → FlagCreated. */
export interface FlagRequest {
  reason: string;
}

export interface FlagCreated {
  flag_id: number;
  status: "open";
}

// ---- Readiness report: GET /api/repos/{id}/report?budget= ----

export interface ReportFeature {
  id: number;
  name: string | null;
  band: Band;
  band_counts: BandCounts;
  nodes: { symbol_id: number; band: Band }[];
}

export interface ReviewPathItem {
  symbol_id: number;
  qualname: string;
  path: string;
  start_line: number;
  band: Band;
  est_min: number;
  missed: string[];
}

export interface ReadinessReport {
  features: ReportFeature[];
  review_path: ReviewPathItem[];
  budget_min: number;
}
