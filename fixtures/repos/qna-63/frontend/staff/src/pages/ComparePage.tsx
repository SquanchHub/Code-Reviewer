import { useEffect, useId, useRef, useState } from 'react';
import { AlertTriangle, FlaskConical, RotateCcw } from 'lucide-react';
import { ApiError, api } from '../lib/api';
import { useCourse } from '../lib/CourseContext';
import type { CompareRequest, CompareResponse, RagProfile, RagStatus } from '../lib/types';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Select } from '../components/ui/select';
import { Textarea } from '../components/ui/textarea';

// Staff compare page (docs/design-rag.md §10.4): one dry-run call of
// POST /rag/compare with the five request fields, and a read-only view of
// the response. Nothing is posted to the board.

// T5's baseline guardrail, verbatim (§7.1), and the T6 baseline (§12).
const BASELINE_PROMPT =
  'Only use the information provided in the tagged context to answer questions. ' +
  'If the context does not contain enough information to answer, say so rather than guessing.';
const BASELINE_THRESHOLD = '0.40';
const BASELINE_MODEL = 'qwen2.5:1.5b';
const BASELINE_PROFILE = 'sliding-window';

const labelClass = 'block text-sm font-medium text-fg-muted space-y-1';

// What staff can do about each error code (§10.2).
const HINTS: Record<string, string> = {
  MODEL_UNAVAILABLE:
    'Pull the model on this server (docker exec <ollama container> ollama pull <model>). Compare never pulls a model or falls back to another one.',
  PROMPT_TOO_LONG: "Shorten the system prompt or the question: together they leave no room in the model's context.",
  PROFILE_NOT_FOUND: 'No ingestion profile with that name exists in this course. Create it on Course materials.',
  PROFILE_NOT_READY: 'The profile has no successful ingestion run yet. Ingest it on Course materials.',
  EMBEDDING_MODEL_UNAVAILABLE: "Infinity doesn't serve this profile's embedding model right now.",
  COLLECTION_GONE: "The profile's stored content is missing. Re-ingest the profile.",
  BUSY: 'Another generation held the model for too long. Try again in a minute.',
  AI_UNAVAILABLE: 'An AI service is down or timed out. Check the service status on Course materials.',
  COMPARE_TIMEOUT: 'The call took longer than the compare deadline. A larger model may be loading; try again.',
  VALIDATION_ERROR: 'Some fields are invalid:',
  FORBIDDEN: 'Only course staff can run comparisons.',
  NOT_FOUND: 'This course was not found, or you are not a member of it.',
};

interface Failure {
  title: string;
  message: string;
  hint?: string;
  issues: string[];
}

function describe(err: unknown): Failure {
  if (err instanceof ApiError) {
    // No JSON body (e.g. a proxy's 502/504 page): the message is just "HTTP <status>".
    const bare = err.message === `HTTP ${err.status}`;
    return {
      title: err.code ? `${err.status} ${err.code}` : `HTTP ${err.status}`,
      message: err.code === 'VALIDATION_ERROR' || bare ? '' : err.message,
      hint: err.code
        ? HINTS[err.code]
        : err.status >= 500
          ? 'The server or a proxy in front of it failed. Check that the stack is running, then try again.'
          : undefined,
      issues: err.issues.map((i) => `${i.loc.filter((p) => p !== 'body').join('.')}: ${i.msg}`),
    };
  }
  return {
    title: 'Request failed',
    message: err instanceof Error ? err.message : 'The server could not be reached.',
    issues: [],
  };
}

function ms(value: number) {
  return value >= 1000 ? `${(value / 1000).toFixed(2)} s` : `${value} ms`;
}

export default function ComparePage() {
  const { courseId } = useCourse();
  const [profiles, setProfiles] = useState<RagProfile[]>([]);
  const [pulled, setPulled] = useState<string[]>([]);
  const [loadError, setLoadError] = useState('');

  const [question, setQuestion] = useState('');
  const [profile, setProfile] = useState('');
  const [threshold, setThreshold] = useState(BASELINE_THRESHOLD);
  const [systemPrompt, setSystemPrompt] = useState(BASELINE_PROMPT);
  const [model, setModel] = useState(BASELINE_MODEL);
  const systemPromptId = useId();

  const [running, setRunning] = useState(false);
  // The result together with the request and course that produced it.
  const [shown, setShown] = useState<{ courseId: number; sent: CompareRequest; result: CompareResponse } | null>(null);
  const [failure, setFailure] = useState<Failure | null>(null);
  // Bumped on every course change and on unmount: a response that arrives
  // under an older epoch belongs to another course (or a page that's gone)
  // and is dropped, so it can never be shown under the current course.
  const epoch = useRef(0);

  const base = `/courses/${courseId}/rag`;
  const ready = profiles.filter((p) => p.ready);

  useEffect(() => {
    const mine = ++epoch.current;
    const current = () => epoch.current === mine;
    setProfiles([]);
    setPulled([]);
    setProfile('');
    setShown(null);
    setFailure(null);
    setRunning(false);
    setLoadError('');
    if (!courseId) return;
    api
      .get<RagProfile[]>(`${base}/profiles`)
      .then((list) => {
        if (!current()) return;
        setProfiles(list);
        const names = list.filter((p) => p.ready).map((p) => p.name);
        setProfile(names.includes(BASELINE_PROFILE) ? BASELINE_PROFILE : (names[0] ?? ''));
      })
      .catch((err) => current() && setLoadError(describe(err).message || describe(err).title));
    // Pulled models only fill the suggestions; the model field stays free
    // text, so an unpulled model can still be tried and its 422 seen.
    api
      .get<RagStatus>(`${base}/status`)
      .then((s) => current() && setPulled(s.pulled_models))
      .catch(() => current() && setPulled([]));
    return () => {
      epoch.current++;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId]);

  async function run(e: React.FormEvent) {
    e.preventDefault();
    const body: CompareRequest = {
      question,
      ingestion_profile: profile,
      similarity_threshold: Number(threshold),
      system_prompt: systemPrompt,
      generation_model: model.trim(),
    };
    if (!courseId) return;
    const mine = epoch.current;
    const forCourse = courseId;
    setRunning(true);
    setFailure(null);
    setShown(null);
    try {
      const out = await api.post<CompareResponse>(`/courses/${forCourse}/rag/compare`, body);
      if (epoch.current === mine) setShown({ courseId: forCourse, sent: body, result: out });
    } catch (err) {
      if (epoch.current === mine) setFailure(describe(err));
    } finally {
      if (epoch.current === mine) setRunning(false);
    }
  }

  if (!courseId) return <p className="px-4 py-6 sm:p-8 text-fg-muted">Choose a course first.</p>;

  return (
    <div className="px-4 py-6 sm:p-8 max-w-5xl mx-auto space-y-8">
      <div>
        <h2 className="text-2xl font-bold text-fg">Compare RAG configurations</h2>
        <p className="mt-1 text-sm text-fg-muted">
          A dry run: retrieval and generation run as for a live question, but nothing is posted
          to the board and no live setting changes.
        </p>
      </div>
      {loadError && (
        <p role="alert" className="rounded-lg border border-danger/40 bg-danger-soft px-4 py-2 text-sm text-danger-text">
          {loadError}
        </p>
      )}

      <Card>
        <CardHeader>
          <h3 className="text-lg font-semibold text-fg flex items-center gap-2">
            <FlaskConical size={16} aria-hidden /> Configuration
          </h3>
        </CardHeader>
        <CardContent>
          <form onSubmit={run} className="space-y-4">
            <label className={labelClass}>
              <span>Question</span>
              <Textarea rows={3} value={question} onChange={(e) => setQuestion(e.target.value)}
                        maxLength={10000} required />
            </label>
            <div className="grid gap-4 md:grid-cols-3">
              <label className={labelClass}>
                <span>Ingestion profile</span>
                <Select className="w-full text-sm" value={profile} onChange={(e) => setProfile(e.target.value)} required>
                  {ready.length === 0 && <option value="">No ready profiles</option>}
                  {ready.map((p) => (
                    <option key={p.name} value={p.name}>
                      {p.name} — {p.embedding_model.split('/').pop()}
                    </option>
                  ))}
                </Select>
              </label>
              <label className={labelClass}>
                <span>Similarity threshold (0–1)</span>
                <Input type="number" min={0} max={1} step="any" value={threshold}
                       onChange={(e) => setThreshold(e.target.value)} required />
              </label>
              <label className={labelClass}>
                <span>Generation model</span>
                <Input list="pulled-models" value={model} onChange={(e) => setModel(e.target.value)} required />
                <datalist id="pulled-models">
                  {pulled.map((m) => <option key={m} value={m} />)}
                </datalist>
              </label>
            </div>
            {ready.length === 0 && profiles.length > 0 && (
              <p className="text-sm text-warning-text">
                No profile has finished ingesting. Ingest one on Course materials first.
              </p>
            )}
            {/* The reset button sits beside the label, not inside it, so it does
                not become part of the textarea's accessible name. */}
            <div className={labelClass}>
              <div className="flex items-center justify-between">
                <label htmlFor={systemPromptId}>System prompt (sent verbatim)</label>
                <button type="button" onClick={() => setSystemPrompt(BASELINE_PROMPT)}
                        className="flex items-center gap-1 rounded text-xs font-medium text-accent-text hover:underline">
                  <RotateCcw size={12} aria-hidden /> Baseline guardrail
                </button>
              </div>
              <Textarea id={systemPromptId} rows={4} value={systemPrompt}
                        onChange={(e) => setSystemPrompt(e.target.value)} maxLength={10000} required />
            </div>
            <div className="flex items-center gap-3">
              <Button type="submit" disabled={running || !profile}>
                {running ? 'Running…' : 'Run comparison'}
              </Button>
              {running && (
                <span className="text-sm text-fg-muted">
                  Generation can take a minute or more, longer when a model has to load.
                </span>
              )}
            </div>
          </form>
        </CardContent>
      </Card>

      {failure && (
        <div role="alert" className="rounded-lg border border-danger/40 bg-danger-soft px-4 py-3 text-sm text-danger-text space-y-1">
          <p className="flex items-center gap-2 font-semibold">
            <AlertTriangle size={16} aria-hidden /> {failure.title}
          </p>
          {failure.message && <p>{failure.message}</p>}
          {failure.hint && <p className="text-fg">{failure.hint}</p>}
          {failure.issues.length > 0 && (
            <ul className="list-disc pl-5">
              {failure.issues.map((i) => <li key={i}>{i}</li>)}
            </ul>
          )}
        </div>
      )}

      {shown && shown.courseId === courseId && <CompareResult result={shown.result} sent={shown.sent} />}
    </div>
  );
}

function CompareResult({ result, sent }: { result: CompareResponse; sent: CompareRequest }) {
  const m = result.metrics;
  const metrics: [string, string][] = [
    ['Embedding', ms(m.embedding_time_ms)],
    ['Retrieval', ms(m.retrieval_time_ms)],
    ['Generation', result.matched ? ms(m.generation_time_ms) : 'skipped'],
    ['CPU (whole machine)', `${m.cpu_percent.toFixed(1)}%`],
  ];

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader className="flex flex-wrap items-center gap-3">
          <h3 className="text-lg font-semibold text-fg">Result</h3>
          {result.matched ? (
            <Badge variant="success">Matched</Badge>
          ) : (
            <Badge variant="warning">No match — left for staff</Badge>
          )}
          <span className="text-xs text-fg-muted">
            {sent.ingestion_profile} · threshold {sent.similarity_threshold} · {sent.generation_model}
          </span>
        </CardHeader>
        <CardContent className="space-y-4">
          <div>
            <h4 className="text-sm font-medium text-fg-muted">Answer</h4>
            {result.answer === null ? (
              <p className="mt-1 text-sm text-fg-muted">
                None: the best similarity was below the threshold, so nothing was generated.
              </p>
            ) : result.answer === '' ? (
              <p className="mt-1 text-sm text-warning-text">The model returned an empty answer.</p>
            ) : (
              <p className="mt-1 whitespace-pre-wrap rounded-lg border border-line bg-surface-muted p-3 text-sm text-fg">
                {result.answer}
              </p>
            )}
          </div>
          <dl className="grid grid-cols-2 gap-3 md:grid-cols-4">
            {metrics.map(([label, value]) => (
              <div key={label} className="rounded-lg border border-line px-3 py-2">
                <dt className="text-xs text-fg-muted">{label}</dt>
                <dd className="text-sm font-medium text-fg">{value}</dd>
              </div>
            ))}
          </dl>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <h3 className="text-lg font-semibold text-fg">
            Retrieved chunks ({result.retrieved_chunks.length})
          </h3>
          <p className="text-xs text-fg-muted">
            The top candidates in score order, including those below the threshold. Only chunks at
            or above it are given to the model.
          </p>
        </CardHeader>
        <CardContent>
          {result.retrieved_chunks.length === 0 ? (
            <p className="text-sm text-fg-muted">Nothing was retrieved: the profile has no content.</p>
          ) : (
            <ol className="space-y-3">
              {result.retrieved_chunks.map((c, i) => {
                const above = c.similarity_score >= sent.similarity_threshold;
                return (
                  <li key={i} className={`rounded-lg border border-line px-4 py-3 ${above ? '' : 'opacity-70'}`}>
                    <div className="flex flex-wrap items-center gap-2 text-sm">
                      <span className="font-medium text-fg">#{i + 1}</span>
                      <Badge variant="outline">{c.resource_type}</Badge>
                      <Badge variant={above ? 'success' : 'default'}>
                        {c.similarity_score.toFixed(3)} {above ? '≥' : '<'} {sent.similarity_threshold}
                      </Badge>
                    </div>
                    <p className="mt-1 break-all font-mono text-xs text-fg-muted">{c.source_url}</p>
                    <details className="mt-2">
                      <summary className="cursor-pointer text-xs font-medium text-accent-text">Chunk text</summary>
                      <p className="mt-2 whitespace-pre-wrap text-sm text-fg">{c.text}</p>
                    </details>
                  </li>
                );
              })}
            </ol>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
