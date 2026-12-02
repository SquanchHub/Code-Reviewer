import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, Archive, ArchiveRestore, Link2, Play, RefreshCw, Star, Upload } from 'lucide-react';
import { api } from '../lib/api';
import { useCourse } from '../lib/CourseContext';
import type {
  ChunkedType,
  ChunkingSpec,
  RagProfile,
  RagResource,
  RagResourceType,
  RagRun,
  RagStatus,
} from '../lib/types';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Select } from '../components/ui/select';

// Course materials for AI answers (docs/design-rag.md §8): register or upload
// resources, define immutable ingestion profiles, ingest, and activate one.

const TYPES: RagResourceType[] = ['syllabus', 'schedule', 'repository'];
const CHUNKED: ChunkedType[] = ['syllabus', 'schedule', 'repo_markdown', 'repo_pdf'];
const MODELS = ['sentence-transformers/all-MiniLM-L6-v2', 'Alibaba-NLP/gte-Qwen2-1.5B-instruct'];
const POLL_MS = 2000;

const fileInputClass =
  'mt-1 block w-full text-sm text-fg-muted file:mr-3 file:cursor-pointer file:rounded-lg file:border file:border-solid ' +
  'file:border-line-strong file:bg-surface file:px-3 file:py-1.5 file:text-sm file:font-medium file:text-fg hover:file:bg-surface-muted';

function message(err: unknown, fallback: string) {
  return err instanceof Error ? err.message : fallback;
}

function kb(bytes: number) {
  return bytes < 1024 ? `${bytes} B` : `${(bytes / 1024).toFixed(1)} KB`;
}

function short(ref: string | undefined) {
  if (!ref) return '—';
  return ref.length > 14 ? `${ref.slice(0, 12)}…` : ref;
}

type FileView = 'text' | 'original' | 'lines' | 'pdf';
const VIEW_LABELS: Record<FileView, string> = { text: 'Text', original: 'Original', lines: 'Lines', pdf: 'PDF' };

/** The views a file supports (§9.4): web pages as text or sandboxed original, markdown as lines, PDFs. */
function fileViews(type: RagResourceType, path: string): FileView[] {
  if (type === 'syllabus' || type === 'schedule') return ['text', 'original'];
  const lower = path.toLowerCase();
  if (lower.endsWith('.md')) return ['lines'];
  if (lower.endsWith('.pdf')) return ['pdf'];
  return [];
}

function defaultChunking(): Record<ChunkedType, ChunkingSpec> {
  return Object.fromEntries(
    CHUNKED.map((t) => [t, { method: 'sliding', size: 254, overlap: 32 }])
  ) as Record<ChunkedType, ChunkingSpec>;
}

export default function ResourcesPage() {
  const { courseId } = useCourse();
  const [resources, setResources] = useState<RagResource[]>([]);
  const [profiles, setProfiles] = useState<RagProfile[]>([]);
  const [runs, setRuns] = useState<Record<string, RagRun>>({});
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<RagStatus | null>(null);
  const [statusFailed, setStatusFailed] = useState(false);

  // Register a URL
  const [urlType, setUrlType] = useState<RagResourceType>('syllabus');
  const [url, setUrl] = useState('');
  const [urlName, setUrlName] = useState('');

  // Upload
  const [upType, setUpType] = useState<RagResourceType>('syllabus');
  const [upName, setUpName] = useState('');
  const fileRef = useRef<HTMLInputElement>(null);
  const folderRef = useRef<HTMLInputElement | null>(null);

  // New profile
  const [profileName, setProfileName] = useState('');
  const [model, setModel] = useState(MODELS[0]);
  const [chunking, setChunking] = useState(defaultChunking);
  const [threshold, setThreshold] = useState('');

  const base = `/courses/${courseId}/rag`;

  async function load() {
    if (!courseId) return;
    const [res, profs] = await Promise.all([
      api.get<RagResource[]>(`${base}/resources`),
      api.get<RagProfile[]>(`${base}/profiles`),
    ]);
    setResources(res);
    setProfiles(profs);
  }

  // Service status (§11) is loaded on its own, so a slow or failing check
  // never blocks the rest of the page.
  async function loadStatus() {
    if (!courseId) return;
    try {
      setStatus(await api.get<RagStatus>(`${base}/status`));
      setStatusFailed(false);
    } catch {
      setStatusFailed(true);
    }
  }

  useEffect(() => {
    setRuns({});
    setStatus(null);
    void load().catch((err) => setError(message(err, 'Failed to load')));
    void loadStatus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId]);

  // Poll runs that are still pending or running.
  useEffect(() => {
    const open = Object.values(runs).filter((r) => r.status === 'pending' || r.status === 'running');
    if (open.length === 0) return;
    const timer = setTimeout(async () => {
      try {
        const fresh = await Promise.all(open.map((r) => api.get<RagRun>(`${base}/runs/${r.id}`)));
        setRuns((prev) => ({ ...prev, ...Object.fromEntries(fresh.map((r) => [r.profile, r])) }));
        if (fresh.some((r) => r.status === 'succeeded' || r.status === 'failed')) await load();
      } catch (err) {
        setError(message(err, 'Failed to poll the run'));
      }
    }, POLL_MS);
    return () => clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runs]);

  async function act(fn: () => Promise<void>, fallback: string) {
    setBusy(true);
    setError('');
    try {
      await fn();
      await load();
    } catch (err) {
      setError(message(err, fallback));
      await load().catch(() => undefined);
    } finally {
      setBusy(false);
    }
  }

  function trackRun(run: RagRun | null | undefined) {
    if (run) setRuns((prev) => ({ ...prev, [run.profile]: run }));
  }

  function register(e: React.FormEvent) {
    e.preventDefault();
    void act(async () => {
      await api.post(`${base}/resources`, { type: urlType, url, display_name: urlName });
      setUrl('');
      setUrlName('');
    }, 'Failed to register the URL');
  }

  function upload(e: React.FormEvent) {
    e.preventDefault();
    const single = fileRef.current?.files?.[0];
    const folder = folderRef.current?.files;
    void act(async () => {
      const form = new FormData();
      form.append('type', upType);
      form.append('display_name', upName);
      if (single) {
        form.append('file', single, single.name);
      } else if (folder && folder.length > 0) {
        // The browser's relative path (starting at the chosen folder) is the stored path.
        for (const f of Array.from(folder)) form.append('files', f, f.webkitRelativePath || f.name);
      } else {
        throw new Error('Choose a file, a zip, or a folder');
      }
      await api.upload(`${base}/resources/upload`, form);
      setUpName('');
      if (fileRef.current) fileRef.current.value = '';
      if (folderRef.current) folderRef.current.value = '';
    }, 'Upload failed');
  }

  function reupload(resource: RagResource, file: File) {
    void act(async () => {
      const form = new FormData();
      form.append('file', file, file.name);
      const out = await api.upload<RagResource>(`${base}/resources/${resource.id}/upload`, form);
      trackRun(out.ingest_run);
    }, 'Re-upload failed');
  }

  function resync(resource: RagResource) {
    void act(async () => {
      const out = await api.post<RagResource>(`${base}/resources/${resource.id}/resync`);
      trackRun(out.ingest_run);
    }, 'Re-sync failed');
  }

  function setArchived(resource: RagResource, archived: boolean) {
    void act(async () => {
      await api.post(`${base}/resources/${resource.id}/${archived ? 'archive' : 'unarchive'}`);
    }, 'Failed to change the archive state');
  }

  function createProfile(e: React.FormEvent) {
    e.preventDefault();
    void act(async () => {
      await api.post(`${base}/profiles`, {
        name: profileName,
        embedding_model: model,
        chunking,
        ...(threshold !== '' ? { default_threshold: Number(threshold) } : {}),
      });
      setProfileName('');
      setChunking(defaultChunking());
      setThreshold('');
    }, 'Failed to create the profile');
  }

  function ingest(profile: RagProfile) {
    void act(async () => {
      trackRun(await api.post<RagRun>(`${base}/profiles/${profile.name}/ingest`));
    }, 'Failed to start ingestion');
  }

  function activate(profile: RagProfile) {
    void act(async () => {
      await api.post(`${base}/profiles/${profile.name}/activate`);
    }, 'Failed to activate the profile');
  }

  function saveThreshold(profile: RagProfile, value: string) {
    const parsed = Number(value);
    if (value === '' || Number.isNaN(parsed) || parsed === profile.default_threshold) return;
    void act(async () => {
      await api.patch(`${base}/profiles/${profile.name}`, { default_threshold: parsed });
    }, 'Failed to save the threshold');
  }

  // Staff file viewer (§9.4): a ticket for this exact snapshot's file. The tab
  // is opened synchronously on click (so popup blockers allow it) and pointed
  // at the view URL once the ticket arrives.
  async function openFile(resource: RagResource, snapshotId: number, path: string, view: FileView) {
    const tab = window.open('', '_blank');
    if (tab) tab.opener = null;
    try {
      const { view_url } = await api.post<{ view_url: string }>(
        `${base}/resources/${resource.id}/files/ticket`,
        { snapshot_id: snapshotId, path, view }
      );
      if (tab) tab.location.href = view_url;
      else window.location.assign(view_url);
    } catch (err) {
      tab?.close();
      setError(message(err, 'Could not open the file'));
    }
  }

  function setSpec(type: ChunkedType, key: 'size' | 'overlap', value: string) {
    setChunking((prev) => ({ ...prev, [type]: { ...prev[type], [key]: Number(value) } }));
  }

  // Comparability check (§8.6): every ready profile's active-run source_refs, side by side.
  const ready = profiles.filter((p) => p.active_run?.source_refs);
  const refKeys = Array.from(
    new Set(ready.flatMap((p) => Object.keys(p.active_run?.source_refs ?? {})))
  ).sort();
  const names = new Map(resources.map((r) => [String(r.id), r.display_name]));
  const identical =
    ready.length > 1 &&
    refKeys.every((k) =>
      ready.every((p) => p.active_run?.source_refs?.[k] === ready[0].active_run?.source_refs?.[k])
    );

  if (!courseId) return <p className="px-4 py-6 sm:p-8 text-fg-muted">Choose a course first.</p>;

  return (
    <div className="px-4 py-6 sm:p-8 max-w-5xl mx-auto space-y-8">
      <h2 className="text-2xl font-bold text-fg">Course materials</h2>
      <ServiceStatus status={status} failed={statusFailed} onRefresh={() => void loadStatus()} />
      {error && (
        <p role="alert" className="rounded-lg border border-danger/40 bg-danger-soft px-4 py-2 text-sm text-danger-text">
          {error}
        </p>
      )}

      <div className="grid gap-6 md:grid-cols-2">
        <Card>
          <CardHeader>
            <h3 className="text-lg font-semibold text-fg flex items-center gap-2">
              <Link2 size={16} /> Register a URL
            </h3>
          </CardHeader>
          <CardContent>
            <form onSubmit={register} className="space-y-3">
              <Select className="text-sm" value={urlType} onChange={(e) => setUrlType(e.target.value as RagResourceType)}>
                {TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
              </Select>
              <Input
                placeholder={urlType === 'repository' ? 'https://git.doit.wisc.edu/group/project' : 'https://…/syllabus.html'}
                value={url}
                onChange={(e) => setUrl(e.target.value)}
                required
              />
              <Input placeholder="Display name" value={urlName} onChange={(e) => setUrlName(e.target.value)} required />
              <Button type="submit" disabled={busy}>Fetch</Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <h3 className="text-lg font-semibold text-fg flex items-center gap-2">
              <Upload size={16} /> Upload
            </h3>
          </CardHeader>
          <CardContent>
            <form onSubmit={upload} className="space-y-3">
              <Select className="text-sm" value={upType} onChange={(e) => setUpType(e.target.value as RagResourceType)}>
                {TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
              </Select>
              <Input placeholder="Display name" value={upName} onChange={(e) => setUpName(e.target.value)} required />
              <label className="block text-sm text-fg-muted">
                A file or a zip
                <input ref={fileRef} type="file" accept=".html,.htm,.md,.pdf,.zip" className={fileInputClass} />
              </label>
              {upType === 'repository' && (
                <label className="block text-sm text-fg-muted">
                  …or a folder
                  <input
                    ref={(el) => {
                      folderRef.current = el;
                      el?.setAttribute('webkitdirectory', '');
                    }}
                    type="file"
                    multiple
                    className={fileInputClass}
                  />
                </label>
              )}
              <Button type="submit" disabled={busy}>Upload</Button>
            </form>
          </CardContent>
        </Card>
      </div>

      <section className="space-y-3">
        <h3 className="text-lg font-semibold text-fg">Resources</h3>
        {resources.length === 0 && <p className="text-sm text-fg-muted">No resources yet.</p>}
        {resources.map((r) => {
          const s = r.current_snapshot;
          const skipped = Object.entries(s?.skipped ?? {});
          return (
            <Card key={r.id} className={`px-6 py-4 ${r.archived_at ? 'opacity-60' : ''}`}>
              <div className="flex items-start justify-between gap-4">
                <div className="min-w-0">
                  <p className="font-semibold text-fg flex flex-wrap items-center gap-2">
                    {r.display_name}
                    <Badge>{r.type}</Badge>
                    <Badge variant="outline">{r.origin}</Badge>
                    {r.archived_at && <Badge variant="warning">archived</Badge>}
                  </p>
                  {r.url && <p className="text-xs text-fg-muted truncate">{r.url}</p>}
                  {s && (
                    <p className="text-xs text-fg-muted mt-1">
                      Snapshot {s.id} · source_ref <code title={s.source_ref}>{short(s.source_ref)}</code> ·{' '}
                      {s.file_count} file{s.file_count === 1 ? '' : 's'}, {kb(s.total_bytes)}
                      {skipped.length > 0 && ` · skipped ${skipped.map(([k, v]) => `${k} ${v}`).join(', ')}`}
                    </p>
                  )}
                  {s && s.files.length > 0 && (
                    <details className="mt-1 text-xs text-fg-muted">
                      <summary className="cursor-pointer">Files</summary>
                      <ul className="mt-1 space-y-0.5">
                        {s.files.map((f) => (
                          <li key={f.path} className="flex flex-wrap items-center gap-2">
                            <code>{f.path}</code> ({kb(f.size)})
                            {fileViews(r.type, f.path).map((v) => (
                              <button
                                key={v}
                                type="button"
                                onClick={() => void openFile(r, s.id, f.path, v)}
                                className="rounded border border-line-strong px-1.5 py-0.5 text-[11px] text-accent-text hover:bg-surface-muted"
                                title={v === 'original' ? 'The uploaded HTML, sandboxed (no scripts)' : `Open the ${v} view`}
                              >
                                {VIEW_LABELS[v]}
                              </button>
                            ))}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                </div>
                <div className="flex shrink-0 gap-2">
                  {r.origin === 'url' ? (
                    <Button variant="outline" size="sm" disabled={busy} onClick={() => resync(r)} title="Re-fetch into a new snapshot">
                      <RefreshCw size={14} />
                    </Button>
                  ) : (
                    <label title="Upload a new snapshot" className="inline-flex cursor-pointer items-center rounded-lg border border-line-strong bg-surface px-3 py-1.5 text-sm text-fg hover:bg-surface-muted focus-within:ring-2 focus-within:ring-focus focus-within:ring-offset-2 focus-within:ring-offset-canvas">
                      <Upload size={14} aria-hidden />
                      <input
                        type="file"
                        aria-label="Upload a new snapshot"
                        className="sr-only"
                        onChange={(e) => {
                          const f = e.target.files?.[0];
                          if (f) reupload(r, f);
                          e.target.value = '';
                        }}
                      />
                    </label>
                  )}
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onClick={() => setArchived(r, !r.archived_at)}
                    title={r.archived_at ? 'Include in future runs' : 'Leave out of future runs'}
                  >
                    {r.archived_at ? <ArchiveRestore size={14} /> : <Archive size={14} />}
                  </Button>
                </div>
              </div>
            </Card>
          );
        })}
      </section>

      <Card>
        <CardHeader>
          <h3 className="text-lg font-semibold text-fg">New ingestion profile</h3>
          <p className="text-xs text-fg-muted">Profiles can't be edited afterwards, except the default threshold.</p>
        </CardHeader>
        <CardContent>
          <form onSubmit={createProfile} className="space-y-3">
            <div className="grid gap-3 md:grid-cols-3">
              <Input placeholder="name, e.g. sliding-window" value={profileName} onChange={(e) => setProfileName(e.target.value)} required />
              <Select className="text-sm" value={model} onChange={(e) => setModel(e.target.value)}>
                {MODELS.map((m) => <option key={m} value={m}>{m}</option>)}
              </Select>
              <Input placeholder="live threshold (0–1; blank = server default, 0.40 for MiniLM)" value={threshold} onChange={(e) => setThreshold(e.target.value)} inputMode="decimal" />
            </div>
            <table className="text-sm text-fg-muted">
              <thead>
                <tr className="text-left text-xs text-fg-muted">
                  <th className="pr-4 font-normal">Type</th>
                  <th className="pr-4 font-normal">Window (tokens)</th>
                  <th className="font-normal">Overlap</th>
                </tr>
              </thead>
              <tbody>
                {CHUNKED.map((t) => (
                  <tr key={t}>
                    <td className="pr-4 py-1">{t}</td>
                    <td className="pr-4 py-1">
                      <Input type="number" min={1} value={chunking[t].size} onChange={(e) => setSpec(t, 'size', e.target.value)} className="w-24" aria-label={`${t} window size`} />
                    </td>
                    <td className="py-1">
                      <Input type="number" min={0} value={chunking[t].overlap} onChange={(e) => setSpec(t, 'overlap', e.target.value)} className="w-24" aria-label={`${t} overlap`} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <Button type="submit" disabled={busy}>Create profile</Button>
          </form>
        </CardContent>
      </Card>

      <section className="space-y-3">
        <h3 className="text-lg font-semibold text-fg">Profiles</h3>
        {profiles.length === 0 && <p className="text-sm text-fg-muted">No profiles yet.</p>}
        {profiles.map((p) => {
          const run = runs[p.name];
          const running = run && (run.status === 'pending' || run.status === 'running');
          return (
            <Card key={p.name} className="px-6 py-4">
              <div className="flex items-start justify-between gap-4">
                <div className="min-w-0 space-y-1">
                  <p className="font-semibold text-fg flex flex-wrap items-center gap-2">
                    {p.name}
                    {p.active ? <Badge variant="success">live</Badge> : p.ready ? <Badge>ready</Badge> : <Badge variant="outline">not ingested</Badge>}
                  </p>
                  <p className="text-xs text-fg-muted">
                    {p.embedding_model} ·{' '}
                    {CHUNKED.map((t) => `${t} ${p.chunking[t].size}/${p.chunking[t].overlap}`).join(', ')}
                  </p>
                  {p.active_run && (
                    <p className="text-xs text-fg-muted">
                      Active run {p.active_run.id}
                      {p.active_run.counts && ` · ${p.active_run.counts.entries ?? 0} entries`}
                    </p>
                  )}
                  {run && (
                    <p className={`text-xs ${run.status === 'failed' ? 'text-danger-text' : 'text-fg-muted'}`}>
                      Run {run.id}: {run.status}
                      {run.error_code && ` (${run.error_code})`}
                    </p>
                  )}
                  <label className="flex items-center gap-2 text-xs text-fg-muted">
                    Live threshold
                    <Input
                      key={`${p.name}-${p.default_threshold}`}
                      defaultValue={p.default_threshold}
                      onBlur={(e) => saveThreshold(p, e.target.value)}
                      className="w-20 py-1 text-xs"
                      inputMode="decimal"
                    />
                  </label>
                </div>
                <div className="flex shrink-0 gap-2">
                  <Button variant="outline" size="sm" disabled={busy || running} onClick={() => ingest(p)}>
                    <span className="flex items-center gap-1.5"><Play size={14} /> {running ? 'Ingesting…' : 'Ingest'}</span>
                  </Button>
                  {p.ready && !p.active && (
                    <Button size="sm" disabled={busy} onClick={() => activate(p)}>
                      <span className="flex items-center gap-1.5"><Star size={14} /> Use for live answers</span>
                    </Button>
                  )}
                </div>
              </div>
            </Card>
          );
        })}
      </section>

      {ready.length > 0 && (
        <section className="space-y-2">
          <h3 className="text-lg font-semibold text-fg">Ingested snapshots by profile</h3>
          <p className="text-xs text-fg-muted">
            Profiles are only comparable when their active runs used the same snapshots.
            {ready.length > 1 && (identical ? ' These all match.' : ' These differ: re-ingest before comparing.')}
          </p>
          <div className="overflow-x-auto">
            <table className="text-xs text-fg-muted">
              <thead>
                <tr className="text-left text-fg-muted">
                  <th className="pr-6 font-normal">Source</th>
                  {ready.map((p) => <th key={p.name} className="pr-6 font-normal">{p.name}</th>)}
                </tr>
              </thead>
              <tbody>
                {refKeys.map((k) => (
                  <tr key={k}>
                    <td className="pr-6 py-0.5">{k === 'historical_qa' ? 'Historical Q&A' : names.get(k) ?? `resource ${k}`}</td>
                    {ready.map((p) => {
                      const ref = p.active_run?.source_refs?.[k];
                      return <td key={p.name} className="pr-6 py-0.5"><code title={ref}>{short(ref)}</code></td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  );
}

const SERVICES: { key: 'infinity' | 'chroma' | 'ollama'; label: string; needed: string }[] = [
  { key: 'infinity', label: 'Embeddings', needed: 'ingestion and answers' },
  { key: 'chroma', label: 'Vector store', needed: 'ingestion and answers' },
  { key: 'ollama', label: 'Answer generation', needed: 'answers' },
];

/** "AI unavailable" banner and service strip (§11). Names only, never error text. */
function ServiceStatus({
  status,
  failed,
  onRefresh,
}: {
  status: RagStatus | null;
  failed: boolean;
  onRefresh: () => void;
}) {
  if (!status && !failed) return <p className="text-sm text-fg-subtle">Checking AI services…</p>;
  const down = status ? SERVICES.filter((s) => status[s.key] === 'down') : SERVICES;
  return (
    <div className="space-y-2">
      {down.length > 0 && (
        <div
          role="alert"
          className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning-soft px-4 py-3 text-sm text-warning-text"
        >
          <AlertTriangle size={16} className="mt-0.5 shrink-0" />
          <div>
            <p className="font-semibold">AI unavailable</p>
            <p>
              {failed
                ? 'The AI service status could not be checked.'
                : `Not reachable: ${down.map((s) => s.label.toLowerCase()).join(', ')}. ` +
                  `Questions are still saved; ${Array.from(new Set(down.map((s) => s.needed))).join(' and ')} ` +
                  'that need these services will not run until they are back.'}
            </p>
          </div>
        </div>
      )}
      {status && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
          {SERVICES.map((s) => (
            <Badge key={s.key} variant={status[s.key] === 'up' ? 'success' : 'warning'}>
              {s.label}: {status[s.key]}
            </Badge>
          ))}
          <span>
            Embedding models: {status.served_embedding_models.join(', ') || 'none'} · Generation models:{' '}
            {status.pulled_models.join(', ') || 'none'}
          </span>
          <Button size="sm" variant="outline" onClick={onRefresh}>
            <span className="flex items-center gap-1.5">
              <RefreshCw size={12} /> Check again
            </span>
          </Button>
        </div>
      )}
    </div>
  );
}
