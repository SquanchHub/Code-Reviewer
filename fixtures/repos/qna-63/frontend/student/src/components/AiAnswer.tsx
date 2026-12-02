import { useState } from 'react';
import { Link } from 'react-router-dom';
import { Bot, ExternalLink, FileText, MessagesSquare } from 'lucide-react';
import { api } from '../lib/api';
import { useCourse } from '../lib/CourseContext';
import type { Citation, Post } from '../lib/types';
import { Badge } from './ui/badge';

// AI answers in the thread (docs/design-rag.md §6.1). The assistant identity
// is chosen only from `author_role === 'AI'`, never from a display name or the
// body, so a human named "QnA Assistant" gets no AI badge or citation UI.
export const ASSISTANT_LABEL = 'QnA Assistant';
export const AI_NOTICE = 'AI-generated answer. It may be wrong; check the sources below.';

export function isAiPost(post: Post): boolean {
  return post.author_role === 'AI';
}

/** The author name and role badge for any post. */
export function PostAuthor({ post }: { post: Post }) {
  if (isAiPost(post)) {
    return (
      <span className="inline-flex items-center gap-1.5 rounded-full bg-ai-soft px-2.5 py-0.5 text-xs font-semibold text-ai-text">
        <Bot size={14} /> {ASSISTANT_LABEL}
      </span>
    );
  }
  return (
    <>
      <span className="font-semibold text-fg">{post.author?.display_name ?? 'Unknown'}</span>
      <Badge variant={post.author_role === 'STAFF' ? 'default' : 'outline'}>
        {post.author_role === 'STAFF' ? 'Course Staff' : 'Student'}
      </Badge>
    </>
  );
}

/** The fixed label above every AI answer; nothing is added to the stored body. */
export function AiAnswerNotice() {
  return (
    <p className="mb-2 flex items-center gap-1.5 text-xs text-ai-text">
      <Bot size={14} /> {AI_NOTICE}
    </p>
  );
}

function isHttpUrl(url: string): boolean {
  try {
    const { protocol } = new URL(url);
    return protocol === 'https:' || protocol === 'http:';
  } catch {
    return false;
  }
}

function CitationTitle({ citation }: { citation: Citation }) {
  const { open, label } = citation;
  if (open.kind === 'external' && isHttpUrl(open.url)) {
    return (
      <a
        href={open.url}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-1 text-accent-text rounded-sm hover:underline"
      >
        {label} <ExternalLink size={12} />
      </a>
    );
  }
  if (open.kind === 'thread') {
    // Each app's own route, so staff stay in the staff app.
    return (
      <Link
        to={`/questions/${open.question_id}`}
        className="inline-flex items-center gap-1 text-accent-text rounded-sm hover:underline"
      >
        <MessagesSquare size={12} /> {label}
      </Link>
    );
  }
  return <AppFileLink citation={citation} />;
}

/**
 * Uploaded course files open through a single-use ticket minted from the
 * citation (docs/design-rag.md §9.4): click → POST …/ticket with the Bearer
 * token → navigate to the returned view URL, whose anchor (#L…, #page=…, or a
 * Text Fragment) the browser applies on arrival.
 */
function AppFileLink({ citation }: { citation: Citation }) {
  const { courseId } = useCourse();
  const [state, setState] = useState<'idle' | 'opening' | 'error'>('idle');
  if (citation.open.kind !== 'app_file') return null;
  const citationId = citation.open.citation_id;

  async function open() {
    if (!courseId) return;
    setState('opening');
    try {
      const { view_url } = await api.post<{ view_url: string }>(
        `/courses/${courseId}/rag/citations/${citationId}/ticket`
      );
      window.location.assign(view_url);
    } catch {
      setState('error');
    }
  }

  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <button
        type="button"
        onClick={open}
        disabled={state === 'opening'}
        className="inline-flex items-center gap-1 text-left text-accent-text rounded-sm hover:underline disabled:opacity-60"
      >
        <FileText size={12} /> {citation.label}
      </button>
      {state === 'error' && (
        <span className="text-xs text-danger-text">Couldn't open this file. Try again.</span>
      )}
    </span>
  );
}

export function CitationList({ citations }: { citations: Citation[] }) {
  if (citations.length === 0) return null;
  return (
    <div className="mt-4 border-t border-line pt-3">
      <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-fg-muted">
        Sources given to the assistant
      </p>
      <ol className="space-y-2">
        {citations.map((citation) => (
          <li key={citation.rank} className="text-sm">
            <div className="flex items-baseline gap-2">
              <span className="text-fg-subtle">{citation.rank}.</span>
              <CitationTitle citation={citation} />
            </div>
            <p className="ml-5 mt-1 whitespace-pre-wrap border-l-2 border-line pl-3 text-xs text-fg-muted">
              {citation.excerpt}
            </p>
          </li>
        ))}
      </ol>
    </div>
  );
}
