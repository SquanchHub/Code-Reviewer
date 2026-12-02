import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, Bot, CheckCircle2, Eye, EyeOff, Lock, LockOpen, ShieldCheck } from 'lucide-react';
import { api } from '../lib/api';
import { useAiPolling } from '../lib/useAiPolling';
import { useCourse } from '../lib/CourseContext';
import type { AiAttempt, QuestionDetail } from '../lib/types';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Textarea } from '../components/ui/textarea';
import { Badge } from '../components/ui/badge';
import { AiAnswerNotice, CitationList, isAiPost, PostAuthor } from '../components/AiAnswer';

export default function QuestionDetailPage() {
  const { courseId } = useCourse();
  const { questionId } = useParams();
  const [question, setQuestion] = useState<QuestionDetail | null>(null);
  const [kind, setKind] = useState<'ANSWER' | 'FOLLOWUP'>('ANSWER');
  const [body, setBody] = useState('');
  const [error, setError] = useState('');
  const [posting, setPosting] = useState(false);
  const [busy, setBusy] = useState(false);

  // Ignore a response for a thread that is no longer shown (navigation, polling).
  const shownKey = useRef('');
  shownKey.current = `${courseId}:${questionId}`;

  async function load() {
    if (!courseId) return;
    const key = `${courseId}:${questionId}`;
    const data = await api.get<QuestionDetail>(`/courses/${courseId}/questions/${questionId}`);
    if (shownKey.current === key) setQuestion(data);
  }

  const pollTimedOut = useAiPolling(
    Boolean(question?.ai_pending),
    `${courseId}:${questionId}`,
    load
  );

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId, questionId]);

  async function handlePost(e: React.FormEvent) {
    e.preventDefault();
    if (!courseId) return;
    setPosting(true);
    setError('');
    try {
      const updated = await api.post<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/posts`,
        { kind, body }
      );
      setQuestion(updated);
      setBody('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to post');
    } finally {
      setPosting(false);
    }
  }

  async function toggleAccepted(postId: number, next: boolean) {
    if (!courseId) return;
    setBusy(true);
    try {
      const updated = await api.patch<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/posts/${postId}/accept`,
        { is_accepted: next }
      );
      setQuestion(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update');
    } finally {
      setBusy(false);
    }
  }

  async function toggleHidden(postId: number, next: boolean) {
    if (!courseId) return;
    setBusy(true);
    try {
      const updated = await api.patch<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/posts/${postId}/hide`,
        { is_hidden: next }
      );
      setQuestion(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update');
    } finally {
      setBusy(false);
    }
  }

  async function toggleThreadOpen() {
    if (!courseId || !question) return;
    setBusy(true);
    try {
      const action = question.status === 'OPEN' ? 'close' : 'reopen';
      const updated = await api.post<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/${action}`
      );
      setQuestion(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update thread status');
    } finally {
      setBusy(false);
    }
  }

  if (!question) return <p className="px-4 py-6 sm:p-8 text-fg-muted">Loading…</p>;

  return (
    <div className="px-4 py-6 sm:p-8 max-w-2xl mx-auto space-y-6">
      <Link
        to="/questions"
        className="inline-flex items-center gap-1.5 text-sm text-fg-muted hover:text-fg"
      >
        <ArrowLeft size={16} /> Back to Questions
      </Link>
      <Card>
        <CardContent className="pt-6">
          <div className="flex items-start justify-between gap-4">
            <h2 className="text-xl font-bold text-fg">{question.title}</h2>
            <div className="flex items-center gap-2">
              <Badge variant={question.status === 'OPEN' ? 'success' : 'outline'}>
                {question.status}
              </Badge>
              <Button size="sm" variant="outline" disabled={busy} onClick={toggleThreadOpen}>
                {question.status === 'OPEN' ? (
                  <span className="flex items-center gap-1.5">
                    <Lock size={14} /> Close thread
                  </span>
                ) : (
                  <span className="flex items-center gap-1.5">
                    <LockOpen size={14} /> Reopen
                  </span>
                )}
              </Button>
            </div>
          </div>
          <p className="text-fg-muted text-sm mt-1">Asked by {question.author.display_name}</p>
          <p className="text-fg mt-4 whitespace-pre-wrap">{question.body}</p>
          <div className="flex gap-1.5 mt-4 flex-wrap">
            {question.categories.map((c) => (
              <Badge key={c.id}>{c.name}</Badge>
            ))}
          </div>
          {question.ai_attempt && <AttemptPanel attempt={question.ai_attempt} />}
        </CardContent>
      </Card>

      {error && <p className="text-danger-text text-sm">{error}</p>}

      {question.ai_pending && (
        <p className="flex items-center gap-2 text-sm text-ai-text" role="status">
          <Bot size={16} className="animate-pulse" />
          {pollTimedOut
            ? 'QnA Assistant is taking longer than expected. Refresh the page later to check.'
            : 'QnA Assistant is checking course materials…'}
        </p>
      )}

      <div className="space-y-3">
        {question.posts.map((post) => (
          <Card
            key={post.id}
            className={`${
              post.is_accepted ? 'border-success' : isAiPost(post) ? 'border-ai/60' : ''
            } ${post.is_hidden ? 'opacity-60' : ''}`}
          >
            <CardContent className="pt-6">
              <div className="flex items-center justify-between gap-3 mb-2 flex-wrap">
                <div className="flex items-center gap-2 flex-wrap">
                  <PostAuthor post={post} />
                  <Badge variant="outline">{post.kind === 'ANSWER' ? 'Answer' : 'Follow-up'}</Badge>
                  {post.is_hidden && (
                    <Badge variant="warning">
                      <EyeOff size={12} className="mr-1" /> Hidden from students
                    </Badge>
                  )}
                </div>
                <div className="flex items-center gap-2">
                {isAiPost(post) && (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() => toggleHidden(post.id, !post.is_hidden)}
                  >
                    <span className="flex items-center gap-1.5">
                      {post.is_hidden ? <Eye size={14} /> : <EyeOff size={14} />}
                      {post.is_hidden ? 'Unhide' : 'Hide'}
                    </span>
                  </Button>
                )}
                {post.kind === 'ANSWER' && (
                  <Button
                    size="sm"
                    variant={post.is_accepted ? 'default' : 'outline'}
                    disabled={busy}
                    onClick={() => toggleAccepted(post.id, !post.is_accepted)}
                  >
                    <span className="flex items-center gap-1.5">
                      {post.is_accepted ? <CheckCircle2 size={14} /> : <ShieldCheck size={14} />}
                      {post.is_accepted ? 'Verified' : 'Mark verified'}
                    </span>
                  </Button>
                )}
                </div>
              </div>
              {isAiPost(post) && <AiAnswerNotice />}
              <p className="text-fg whitespace-pre-wrap">{post.body}</p>
              {isAiPost(post) && <CitationList citations={post.citations} />}
            </CardContent>
          </Card>
        ))}
      </div>

      {question.status === 'OPEN' ? (
        <Card>
          <CardContent className="pt-6">
            <form onSubmit={handlePost} className="space-y-3">
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setKind('ANSWER')}
                  aria-pressed={kind === 'ANSWER'}
                  className={`rounded-lg px-3 py-1.5 text-sm font-medium border transition-colors ${
                    kind === 'ANSWER'
                      ? 'bg-accent border-accent text-accent-fg'
                      : 'border-line-strong text-fg-muted hover:bg-surface-muted hover:text-fg'
                  }`}
                >
                  Answer
                </button>
                <button
                  type="button"
                  onClick={() => setKind('FOLLOWUP')}
                  aria-pressed={kind === 'FOLLOWUP'}
                  className={`rounded-lg px-3 py-1.5 text-sm font-medium border transition-colors ${
                    kind === 'FOLLOWUP'
                      ? 'bg-accent border-accent text-accent-fg'
                      : 'border-line-strong text-fg-muted hover:bg-surface-muted hover:text-fg'
                  }`}
                >
                  Follow-up
                </button>
              </div>
              <Textarea
                placeholder={kind === 'ANSWER' ? 'Write an answer…' : 'Add a follow-up…'}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={4}
                required
              />
              <Button type="submit" disabled={posting}>
                {posting ? 'Posting…' : 'Post'}
              </Button>
            </form>
          </CardContent>
        </Card>
      ) : (
        <p className="flex items-center gap-2 text-fg-subtle text-sm">
          <Lock size={14} /> This thread is closed. Reopen it above to add more posts.
        </p>
      )}
    </div>
  );
}

/** Staff-only diagnostics for the question's AI attempt (design-rag.md §6.1). */
function AttemptPanel({ attempt }: { attempt: AiAttempt }) {
  const rows: [string, string][] = [
    ['Status', attempt.error_code ? `${attempt.status} (${attempt.error_code})` : attempt.status],
    ['Profile', attempt.ingestion_profile ?? '—'],
    ['Embedding model', attempt.embedding_model ?? '—'],
    ['Generation model', attempt.generation_model ?? '—'],
    [
      'Top similarity / threshold',
      `${attempt.top_similarity?.toFixed(3) ?? '—'} / ${attempt.threshold_used?.toFixed(2) ?? '—'}`,
    ],
  ];
  if (attempt.truncated) rows.push(['Answer', 'cut off at the length limit']);
  if (attempt.query_truncated) rows.push(['Question', 'shortened for retrieval']);
  return (
    <details className="mt-4 rounded-lg border border-line px-3 py-2 text-xs text-fg-muted">
      <summary className="cursor-pointer text-fg-muted">AI attempt: {attempt.status}</summary>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-fg-subtle">{k}</dt>
            <dd className="text-fg-muted break-all">{v}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}
