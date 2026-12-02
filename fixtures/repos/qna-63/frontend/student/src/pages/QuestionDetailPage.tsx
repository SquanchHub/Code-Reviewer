import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, Bot, CheckCircle2, Lock } from 'lucide-react';
import { api } from '../lib/api';
import { useAiPolling } from '../lib/useAiPolling';
import { useCourse } from '../lib/CourseContext';
import type { QuestionDetail } from '../lib/types';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Textarea } from '../components/ui/textarea';
import { Badge } from '../components/ui/badge';
import { AiAnswerNotice, CitationList, isAiPost, PostAuthor } from '../components/AiAnswer';

export default function QuestionDetailPage() {
  const { courseId } = useCourse();
  const { questionId } = useParams();
  const [question, setQuestion] = useState<QuestionDetail | null>(null);
  const [kind, setKind] = useState<'ANSWER' | 'FOLLOWUP'>('FOLLOWUP');
  const [body, setBody] = useState('');
  const [error, setError] = useState('');
  const [posting, setPosting] = useState(false);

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
            <Badge variant={question.status === 'OPEN' ? 'success' : 'outline'}>
              {question.status}
            </Badge>
          </div>
          <p className="text-fg-muted text-sm mt-1">
            Asked by {question.author.display_name}
          </p>
          <p className="text-fg mt-4 whitespace-pre-wrap">{question.body}</p>
          <div className="flex gap-1.5 mt-4 flex-wrap">
            {question.categories.map((c) => (
              <Badge key={c.id}>{c.name}</Badge>
            ))}
          </div>
        </CardContent>
      </Card>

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
            className={
              post.is_accepted ? 'border-success' : isAiPost(post) ? 'border-ai/60' : ''
            }
          >
            <CardContent className="pt-6">
              <div className="flex items-center justify-between gap-3 mb-2">
                <div className="flex items-center gap-2">
                  <PostAuthor post={post} />
                  <Badge variant="outline">{post.kind === 'ANSWER' ? 'Answer' : 'Follow-up'}</Badge>
                </div>
                {post.is_accepted && (
                  <span className="flex items-center gap-1 text-success-text text-sm">
                    <CheckCircle2 size={16} /> Verified by staff
                  </span>
                )}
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
              </div>
              <Textarea
                placeholder={kind === 'ANSWER' ? 'Write an answer…' : 'Add a follow-up…'}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={4}
                required
              />
              {error && <p className="text-danger-text text-sm">{error}</p>}
              <Button type="submit" disabled={posting}>
                {posting ? 'Posting…' : 'Post'}
              </Button>
            </form>
          </CardContent>
        </Card>
      ) : (
        <p className="flex items-center gap-2 text-fg-subtle text-sm">
          <Lock size={14} /> This thread was closed by course staff and no longer accepts new posts.
        </p>
      )}
    </div>
  );
}
