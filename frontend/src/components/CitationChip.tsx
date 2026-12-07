import { useEffect, useId, useState } from "react";

import { ApiError, api } from "../api/client.ts";
import type { Citation, FileLines } from "../api/types.ts";

interface CitationChipProps {
  cite: Citation;
  /** Shown before the location, e.g. a function name: "plan_week · services/planner.py:12". */
  label?: string;
  /**
   * When set, the chip is a button that opens the cited lines from
   * GET /repos/{repoId}/files/{file_id}?start&end. Without it the chip is plain text.
   */
  repoId?: number;
  /** Start with the lines open (and loading), e.g. after the student clicked a graph node. */
  defaultOpen?: boolean;
}

type LinesState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "loaded"; data: FileLines }
  | { status: "error"; message: string };

export function formatCitation({ path, start, end }: Pick<Citation, "path" | "start" | "end">): string {
  return start === end ? `${path}:${start}` : `${path}:${start}–${end}`;
}

export default function CitationChip(props: CitationChipProps) {
  const { cite, repoId } = props;
  // A new citation in the same spot (next question, another node) starts closed with no cached lines.
  return <CitationChipInner key={`${repoId ?? ""}:${cite.file_id}:${cite.start}:${cite.end}`} {...props} />;
}

function CitationChipInner({ cite, label, repoId, defaultOpen = false }: CitationChipProps) {
  const [open, setOpen] = useState(defaultOpen && repoId !== undefined);
  const [lines, setLines] = useState<LinesState>({ status: "idle" });
  const panelId = useId();
  const text = label ? `${label} · ${formatCitation(cite)}` : formatCitation(cite);

  const load = async () => {
    if (repoId === undefined) return;
    setLines({ status: "loading" });
    try {
      const query = new URLSearchParams({ start: String(cite.start), end: String(cite.end) });
      const data = await api.get<FileLines>(`/repos/${repoId}/files/${cite.file_id}?${query.toString()}`);
      setLines({ status: "loaded", data });
    } catch (err) {
      setLines({
        status: "error",
        message: err instanceof ApiError ? err.detail : "Could not load these lines.",
      });
    }
  };

  // Mount-only: a new citation remounts this component (see the key in CitationChip).
  useEffect(() => {
    if (open) void load();
  }, []);

  if (repoId === undefined) {
    return <span className="chip">{text}</span>;
  }

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next && (lines.status === "idle" || lines.status === "error")) void load();
  };

  return (
    <span className="citation">
      <button
        type="button"
        className="chip chip-button"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        onClick={toggle}
      >
        {text}
      </button>
      {open && (
        <span id={panelId} className="citation-lines" role="region" aria-label={`Lines ${formatCitation(cite)}`}>
          {lines.status === "loading" && <span className="muted">Loading lines…</span>}
          {lines.status === "error" && (
            <span className="citation-error" role="alert">
              <span className="error-text">{lines.message}</span>{" "}
              <button type="button" className="btn ghost small" onClick={() => void load()}>
                Try again
              </button>
            </span>
          )}
          {lines.status === "loaded" && <CodeLines data={lines.data} />}
        </span>
      )}
    </span>
  );
}

function CodeLines({ data }: { data: FileLines }) {
  const width = String(data.start + data.lines.length - 1).length;
  // <code> styled as a block, not <pre>, so the chip stays valid inside headings and paragraphs.
  return (
    <code className="code-block">
      {data.lines.map((line, i) => `${String(data.start + i).padStart(width)}  ${line}`).join("\n")}
    </code>
  );
}
