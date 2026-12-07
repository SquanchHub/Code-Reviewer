import { type ReactNode, useEffect, useRef } from "react";

import type { Band, GraphNode } from "../../api/types.ts";
import BandBadge from "../BandBadge.tsx";
import CitationChip from "../CitationChip.tsx";
import type { Box, DrawnEdge, GhostBox, SymbolBox } from "./model.ts";

// The panel under the graph for the selected box: its cited lines (CitationChip, opened at once),
// and what it calls and is called by, as buttons that move the selection. Names and lines only:
// nothing here explains the code (spec: attempt before explanation).

interface NodeDetailsProps {
  id: string;
  box: Box;
  repoId: number;
  boxes: Map<string, Box>;
  edges: DrawnEdge[];
  band: Band | undefined;
  onSelect: (key: string) => void;
  onClose: () => void;
  renderDetails?: (node: GraphNode) => ReactNode;
}

export default function NodeDetails(props: NodeDetailsProps) {
  const { id, box, onClose } = props;
  const title = box.kind === "symbol" ? box.name : "Unresolved call";
  const sectionRef = useRef<HTMLElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);

  // Picking a name in "Calls" / "Called by" replaces the button that had focus; move focus to the
  // new heading instead of letting it fall to the page. A click on a graph box keeps its focus.
  useEffect(() => {
    const active = document.activeElement;
    if (active === document.body || (active && sectionRef.current?.contains(active))) headingRef.current?.focus();
  }, [box.key]);

  return (
    <section id={id} ref={sectionRef} className="fg-details" aria-label={`Details: ${title}`}>
      <div className="row fg-details-head">
        <h3 ref={headingRef} tabIndex={-1}>
          {box.kind === "symbol" ? <code>{box.name}</code> : title}
          {box.kind === "symbol" && props.band && (
            <>
              {" "}
              <BandBadge band={props.band} />
            </>
          )}
        </h3>
        <button type="button" className="btn ghost small" onClick={onClose}>
          Close
        </button>
      </div>
      {box.kind === "symbol" ? <SymbolDetails {...props} box={box} /> : <GhostDetails {...props} box={box} />}
    </section>
  );
}

function SymbolDetails({ box, repoId, boxes, edges, onSelect, renderDetails }: NodeDetailsProps & { box: SymbolBox }) {
  const { node } = box;
  // A call to itself isn't drawn as an arrow, so it is listed here with its lines, under both.
  const self: DrawnEdge[] =
    box.selfCallLines.length > 0
      ? [{ key: `${box.key}->self`, source: box.key, target: box.key, resolved: true, callLines: box.selfCallLines }]
      : [];
  const calls = [...edges.filter((edge) => edge.source === box.key), ...self];
  const calledBy = [...edges.filter((edge) => edge.target === box.key), ...self];
  const facts = [
    node.kind,
    node.is_entry_point ? `entry point${node.label ? ` ${node.label}` : ""}` : null,
    box.selfCallLines.length > 0 ? "calls itself" : null,
  ].filter(Boolean);

  return (
    <>
      <p className="muted fg-details-meta">
        <code className="path">{node.qualname}</code> · {facts.join(" · ")}
      </p>
      <CitationChip
        cite={{ file_id: node.file_id, path: node.path, start: node.start_line, end: node.end_line }}
        label={box.name}
        repoId={repoId}
        defaultOpen
      />
      <div className="fg-links">
        <EdgeList title="Calls" edges={calls} end="target" current={box.key} boxes={boxes} onSelect={onSelect} />
        <EdgeList title="Called by" edges={calledBy} end="source" current={box.key} boxes={boxes} onSelect={onSelect} />
      </div>
      {renderDetails?.(node)}
    </>
  );
}

function GhostDetails({ box, repoId }: NodeDetailsProps & { box: GhostBox }) {
  const { caller } = box;
  return (
    <>
      <p className="fg-ghost-text">
        <code>{box.calleeText}</code>
      </p>
      <p className="muted fg-details-meta">
        Viva couldn't match this call to a function in your code (for example a library call, or a call through a
        variable), so the graph doesn't follow it.
      </p>
      <p className="muted fg-details-meta">
        Called from <code className="path">{caller.qualname}</code>:
      </p>
      <ul className="fg-call-sites">
        {box.callLines.map((line) => (
          <li key={line}>
            <CitationChip
              cite={{ file_id: caller.file_id, path: caller.path, start: line, end: line }}
              label="call"
              repoId={repoId}
              defaultOpen={box.callLines.length === 1}
            />
          </li>
        ))}
      </ul>
    </>
  );
}

function EdgeList({
  title,
  edges,
  end,
  current,
  boxes,
  onSelect,
}: {
  title: string;
  edges: DrawnEdge[];
  end: "source" | "target";
  /** The box the panel is about; a call to it from itself is text, not a button. */
  current: string;
  boxes: Map<string, Box>;
  onSelect: (key: string) => void;
}) {
  return (
    <div>
      <h4>
        {title} ({edges.length})
      </h4>
      {edges.length === 0 ? (
        <p className="muted">None in this feature.</p>
      ) : (
        <ul>
          {edges.map((edge) => {
            const other = boxes.get(edge[end]);
            if (!other) return null;
            const name = other.kind === "symbol" ? other.name : other.shortText;
            return (
              <li key={edge.key}>
                {other.key === current ? (
                  <>
                    <code>{name}</code> <span className="muted">(itself, recursive)</span>
                  </>
                ) : (
                  <button type="button" className="link-button" onClick={() => onSelect(other.key)}>
                    <code>{name}</code>
                  </button>
                )}
                <span className="muted">
                  {" "}
                  {edge.resolved ? "" : "unresolved · "}line{edge.callLines.length === 1 ? "" : "s"}{" "}
                  {edge.callLines.join(", ")}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
