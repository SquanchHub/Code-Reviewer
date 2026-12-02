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
}
