export interface MyCourse {
  id: number;
  name: string;
  semester: string;
  role: 'STUDENT' | 'STAFF';
}

export interface Category {
  id: number;
  course_id: number;
  name: string;
  description: string;
  created_at: string;
}

export interface AuthorSummary {
  id: string;
  display_name: string;
}

export interface QuestionSummary {
  id: number;
  course_id: number;
  title: string;
  status: 'OPEN' | 'CLOSED';
  author: AuthorSummary;
  categories: Category[];
  post_count: number;
  has_accepted_answer: boolean;
  created_at: string;
  updated_at: string;
}

// --- AI answers (docs/design-rag.md §6.1) ---

export type CitationResourceType =
  | 'syllabus'
  | 'schedule'
  | 'repo_markdown'
  | 'repo_pdf'
  | 'historical_qa';

/** How a cited source opens. `app_file` needs a citation ticket (§9.4). */
export type CitationOpen =
  | { kind: 'external'; url: string }
  | {
      kind: 'app_file';
      citation_id: number;
      view: 'text' | 'lines' | 'pdf';
      lines?: { start: number; end: number };
      page?: number;
    }
  | { kind: 'thread'; question_id: number };

export interface Citation {
  rank: number;
  resource_type: CitationResourceType;
  label: string;
  excerpt: string;
  open: CitationOpen;
}

export interface Post {
  id: number;
  question_id: number;
  /** null exactly for AI posts; decide on `author_role`, never on this (§6.1). */
  author: AuthorSummary | null;
  author_role: 'STUDENT' | 'STAFF' | 'AI';
  kind: 'ANSWER' | 'FOLLOWUP';
  body: string;
  is_accepted: boolean;
  accepted_by: AuthorSummary | null;
  accepted_at: string | null;
  created_at: string;
  /** Empty for human posts. */
  citations: Citation[];
  /** Staff view only: absent for everyone else (§6.10). */
  is_hidden?: boolean;
  hidden_by?: AuthorSummary | null;
  hidden_at?: string | null;
}

export interface QuestionDetail {
  id: number;
  course_id: number;
  title: string;
  body: string;
  status: 'OPEN' | 'CLOSED';
  author: AuthorSummary;
  categories: Category[];
  posts: Post[];
  closed_by: AuthorSummary | null;
  closed_at: string | null;
  created_at: string;
  updated_at: string;
  /** True while an AI answer is pending or running (§6.1). */
  ai_pending: boolean;
  /** Staff view only; null when the question has no attempt (§5). */
  ai_attempt?: AiAttempt | null;
}

export interface AiAttempt {
  status:
    | 'pending'
    | 'running'
    | 'answered'
    | 'no_match'
    | 'failed'
    | 'skipped_closed'
    | 'skipped_no_profile'
    | 'skipped_busy';
  error_code: string | null;
  ingestion_profile: string | null;
  embedding_model: string | null;
  generation_model: string | null;
  threshold_used: number | null;
  top_similarity: number | null;
  truncated: boolean;
  query_truncated: boolean;
  finished_at: string | null;
}

// --- RAG resources and ingestion profiles (docs/design-rag.md §8, §13) ---

export type RagResourceType = 'syllabus' | 'schedule' | 'repository';

export interface RagFileSummary {
  path: string;
  content_type: string;
  size: number;
  sha256: string;
}

export interface RagSnapshot {
  id: number;
  source_ref: string;
  fetched_at: string;
  file_count: number;
  total_bytes: number;
  skipped: Record<string, number>;
  files: RagFileSummary[];
}

export interface RagResource {
  id: number;
  type: RagResourceType;
  origin: 'url' | 'upload';
  url: string | null;
  project_path: string | null;
  display_name: string;
  archived_at: string | null;
  created_at: string;
  current_snapshot: RagSnapshot | null;
  ingest_run?: RagRun | null;
}

export interface RagRun {
  id: number;
  profile: string;
  status: 'pending' | 'running' | 'succeeded' | 'failed';
  error_code: string | null;
  collection_name: string | null;
  source_refs: Record<string, string> | null;
  counts: Record<string, number> | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  retired_at: string | null;
}

export type ChunkedType = 'syllabus' | 'schedule' | 'repo_markdown' | 'repo_pdf';

export interface ChunkingSpec {
  method: 'sliding';
  size: number;
  overlap: number;
}

export interface RagProfile {
  name: string;
  embedding_model: string;
  query_instruction: string;
  document_prefix: string;
  chunking: Record<ChunkedType, ChunkingSpec>;
  default_threshold: number;
  ready: boolean;
  active: boolean;
  active_run: RagRun | null;
  created_at: string;
}

// --- RAG service status (docs/design-rag.md §11; staff only) ---

export interface RagStatus {
  infinity: 'up' | 'down';
  chroma: 'up' | 'down';
  ollama: 'up' | 'down';
  served_embedding_models: string[];
  pulled_models: string[];
  profiles: { name: string; ready: boolean; active: boolean }[];
  pipeline_env: Record<string, number>;
}

// --- RAG compare (T6 fixed contract, docs/design-rag.md §10; staff only) ---

export interface CompareRequest {
  question: string;
  ingestion_profile: string;
  similarity_threshold: number;
  system_prompt: string;
  generation_model: string;
}

export interface CompareChunk {
  resource_type: string;
  source_url: string;
  similarity_score: number;
  text: string;
}

export interface CompareResponse {
  matched: boolean;
  retrieved_chunks: CompareChunk[];
  answer: string | null;
  metrics: {
    embedding_time_ms: number;
    retrieval_time_ms: number;
    generation_time_ms: number;
    cpu_percent: number;
  };
}
