import "@xyflow/react/dist/style.css";

import { Controls, type Edge, MarkerType, ReactFlow, type ReactFlowInstance } from "@xyflow/react";
import { type FocusEvent, type ReactNode, useCallback, useId, useMemo, useRef, useState } from "react";

import type { Band, FeatureGraph as FeatureGraphData, GraphNode } from "../../api/types.ts";
import { BANDS } from "../../api/types.ts";
import BandBadge from "../BandBadge.tsx";
import { type BoxNode, GhostNodeView, SelectionContext, SymbolNodeView } from "./GraphNodes.tsx";
import { buildGraphModel, initialViewport, NODE_HEIGHT, NODE_WIDTH, readingOrder } from "./model.ts";
import NodeDetails from "./NodeDetails.tsx";

// <FeatureGraph> (workplan S-5): one feature's call graph, top-down from its entry point.
// Used on screen 3 (names and arrows only) and screen 5 (coloured by mastery via `bands`).
// It draws exactly the nodes and edges of GET /repos/{id}/features/{fid}/graph: solid arrows for
// resolved calls, dashed arrows to grey boxes for unresolved ones (`target: null`).

export interface FeatureGraphProps {
  repoId: number;
  graph: FeatureGraphData;
  /**
   * Mastery band per symbol id. When set, boxes are coloured by band and a band legend is shown;
   * a symbol with no entry stays uncoloured. Omit it for names and arrows only (screen 3).
   */
  bands?: Partial<Record<number, Band>>;
  /** Accessible name for the graph, e.g. "Feature graph for Meal planning". */
  label?: string;
  /** Extra content under the selected function's lines (screen 5: its questions and evidence). */
  renderDetails?: (node: GraphNode) => ReactNode;
}

const NODE_TYPES = { symbol: SymbolNodeView, ghost: GhostNodeView };
const EDGE_COLOR = "#8b93a7";
// Shared by the first fit and the Fit View button, so the button returns to the starting view.
// Padding numbers are pixels in React Flow 13; the right side clears the zoom buttons.
const FIT_VIEW = { padding: { top: 20, bottom: 20, left: 20, right: 52 }, maxZoom: 1 };

export default function FeatureGraph({ repoId, graph, bands, label, renderDetails }: FeatureGraphProps) {
  const [showUnresolved, setShowUnresolved] = useState(true);
  const [selected, setSelected] = useState<string | null>(null);
  // Set when the graph mounts: whether it opened at its entry point, and the zoom that fits it all.
  const [view, setView] = useState({ partial: false, fitZoom: 1 });
  const detailsId = useId();
  const toggleId = useId();
  const canvasRef = useRef<HTMLDivElement>(null);
  const flowRef = useRef<ReactFlowInstance<BoxNode, Edge> | null>(null);

  const model = useMemo(() => buildGraphModel(graph, { showUnresolved }), [graph, showUnresolved]);
  const boxes = useMemo(() => new Map(model.boxes.map((box) => [box.key, box])), [model]);
  // A selection that's no longer drawn (unresolved calls hidden) closes the panel.
  const selectedBox = selected === null ? undefined : boxes.get(selected);

  const select = useCallback((key: string) => setSelected((current) => (current === key ? null : key)), []);
  const selection = useMemo(() => ({ selected, detailsId }), [selected, detailsId]);

  // Closing the panel puts focus back on the box it was opened from.
  const close = () => {
    const key = selected;
    setSelected(null);
    const button = [...(canvasRef.current?.querySelectorAll<HTMLElement>(".react-flow__node") ?? [])]
      .find((el) => el.dataset.id === key)
      ?.querySelector("button");
    button?.focus();
  };

  const bandOf = (key: string): Band | undefined => {
    const box = boxes.get(key);
    return bands && box?.kind === "symbol" ? bands[box.node.id] : undefined;
  };
  // The band values themselves, so a parent passing a new but equal `bands` object doesn't rebuild
  // the nodes (which makes React Flow hide and re-measure every box).
  const bandSignature = model.boxes.map((box) => bandOf(box.key) ?? "").join(",");

  const nodes = useMemo<BoxNode[]>(
    () =>
      // Reading order is the DOM order, so Tab walks the graph top-down, left to right.
      readingOrder(model).map((box) => ({
        id: box.key,
        type: box.kind,
        position: model.positions.get(box.key) ?? { x: 0, y: 0 },
        width: NODE_WIDTH,
        height: NODE_HEIGHT,
        data: { box, band: bandOf(box.key) },
      })),
    // bandOf only reads `bands`, which bandSignature stands for.
    [model, bandSignature],
  );

  // Tabbing to a box outside the visible part of the graph pans to it. Only for keyboard focus
  // (:focus-visible), so a mouse click on a half-visible box doesn't move the graph.
  const panToFocused = (event: FocusEvent<HTMLDivElement>) => {
    const target = event.target;
    const canvas = canvasRef.current;
    const flow = flowRef.current;
    if (!canvas || !flow || !target.classList.contains("fg-node")) return;
    // The browser scrolls React Flow's clipped container to show an off-screen box; undo that so
    // the pane and the viewport stay aligned, and pan the viewport instead.
    for (const el of [canvas, ...canvas.querySelectorAll<HTMLElement>(".react-flow, .react-flow__renderer")]) {
      el.scrollTop = 0;
      el.scrollLeft = 0;
    }
    if (!target.matches(":focus-visible")) return;
    const c = canvas.getBoundingClientRect();
    const r = target.getBoundingClientRect();
    const margin = 8;
    if (
      r.left >= c.left + margin &&
      r.right <= c.right - margin &&
      r.top >= c.top + margin &&
      r.bottom <= c.bottom - margin
    ) {
      return;
    }
    const key = target.closest<HTMLElement>(".react-flow__node")?.dataset.id;
    const at = key === undefined ? undefined : model.positions.get(key);
    if (!at) return;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    void flow.setCenter(at.x + NODE_WIDTH / 2, at.y + NODE_HEIGHT / 2, {
      zoom: flow.getZoom(),
      duration: reduceMotion ? 0 : 200,
    });
  };

  const edges = useMemo<Edge[]>(
    () =>
      model.edges.map((edge) => ({
        id: edge.key,
        source: edge.source,
        target: edge.target,
        className: edge.resolved ? "fg-edge" : "fg-edge fg-edge-unresolved",
        style: { stroke: EDGE_COLOR, strokeWidth: 1.5, strokeDasharray: edge.resolved ? undefined : "5 4" },
        markerEnd: { type: MarkerType.ArrowClosed, color: EDGE_COLOR, width: 16, height: 16 },
      })),
    [model],
  );

  const symbolCount = graph.nodes.length;
  const resolvedCount = model.edges.filter((edge) => edge.resolved).length;
  const name = label ?? `Feature graph${graph.feature.name ? ` for ${graph.feature.name}` : ""}`;
  const summary =
    `${name}: ${plural(symbolCount, "function")}, ${plural(resolvedCount, "call")} between them` +
    (model.unresolvedCount > 0 ? `, ${plural(model.unresolvedCount, "unresolved call")}` : "") +
    ". Each box is a button that opens its lines.";

  return (
    <div className="fg">
      <div className="fg-canvas" role="group" aria-label={summary} ref={canvasRef} onFocus={panToFocused}>
        <SelectionContext.Provider value={selection}>
          <ReactFlow<BoxNode, Edge>
            // Remount on a new feature or toggle so the view is fitted to the new layout.
            key={`${graph.feature.id}:${showUnresolved}`}
            nodes={nodes}
            edges={edges}
            nodeTypes={NODE_TYPES}
            onNodeClick={(_, node) => select(node.id)}
            nodesDraggable={false}
            nodesConnectable={false}
            nodesFocusable={false}
            edgesFocusable={false}
            elementsSelectable={false}
            // The page keeps scrolling over the graph; zoom with the buttons, pinch or Ctrl + scroll.
            zoomOnScroll={false}
            preventScrolling={false}
            // Low enough that Fit View can always show the whole graph, however big.
            minZoom={Math.min(0.2, view.fitZoom)}
            maxZoom={2}
            // Positions and sizes are known from dagre, so the first view is set without measuring.
            onInit={(flow) => {
              flowRef.current = flow;
              const el = canvasRef.current;
              if (!el) return;
              const { viewport, whole, fitZoom } = initialViewport(model, el.clientWidth, el.clientHeight, FIT_VIEW);
              setView({ partial: !whole, fitZoom });
              void flow.setViewport(viewport);
            }}
          >
            <Controls
              showInteractive={false}
              fitViewOptions={FIT_VIEW}
              position="top-right"
              aria-label="Zoom and fit the graph"
            />
          </ReactFlow>
        </SelectionContext.Provider>
      </div>

      <div className="legend fg-legend">
        <span>
          <span className="fg-swatch" aria-hidden="true" /> call found in your code
        </span>
        <span>
          <span className="fg-swatch dashed" aria-hidden="true" /> call Viva couldn't resolve (library or dynamic)
        </span>
        {bands && (
          <span className="fg-band-legend">
            {BANDS.map((band) => (
              <BandBadge key={band} band={band}>
                {band === "not_yet" ? "not yet asked" : undefined}
              </BandBadge>
            ))}
          </span>
        )}
        <span>click a box to open its lines</span>
      </div>

      {view.partial && (
        <p className="muted fg-note">
          This graph is large, so it opens at its entry point at a readable size. Drag to move around, or press Tab to
          go from box to box. Fit View (top right) shows the whole graph, with smaller text.
        </p>
      )}

      {model.unresolvedCount > 0 && (
        <label className="fg-toggle" htmlFor={toggleId}>
          <input
            id={toggleId}
            type="checkbox"
            checked={showUnresolved}
            onChange={(event) => setShowUnresolved(event.target.checked)}
          />{" "}
          Show unresolved calls ({model.unresolvedCount})
        </label>
      )}

      {model.callCount === 0 && <p className="muted fg-note">No calls were found from this entry point.</p>}
      {model.droppedEdges > 0 && (
        <p className="muted fg-note">
          {plural(model.droppedEdges, "call")} not drawn: the server listed {model.droppedEdges === 1 ? "it" : "them"}{" "}
          without both ends in this feature.
        </p>
      )}

      {selectedBox && (
        <NodeDetails
          id={detailsId}
          box={selectedBox}
          repoId={repoId}
          boxes={boxes}
          edges={model.edges}
          band={bandOf(selectedBox.key)}
          onSelect={select}
          onClose={close}
          renderDetails={renderDetails}
        />
      )}
    </div>
  );
}

function plural(n: number, noun: string): string {
  return `${n} ${noun}${n === 1 ? "" : "s"}`;
}
