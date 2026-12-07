// Turns a GET /repos/{id}/features/{fid}/graph response (workplan §4.4) into positioned nodes and
// edges. Pure, so the rules are easy to check: only what the backend returned is drawn, and
// nothing is inferred. Layout is dagre, top-down from the entry point.

import dagre from "@dagrejs/dagre";
import { type FitViewOptions, getViewportForBounds, type Viewport } from "@xyflow/react";

import type { Band, FeatureGraph, GraphEdge, GraphNode } from "../../api/types.ts";

// Box size, also set on each React Flow node so the CSS and the layout can't disagree.
export const NODE_WIDTH = 176;
export const NODE_HEIGHT = 52;

/** Unresolved `callee_text` is `ast.unparse` of the call target (up to 500 chars); boxes show this much. */
const MAX_GHOST_TEXT = 40;

/** A symbol from the graph response. */
export interface SymbolBox {
  kind: "symbol";
  key: string;
  node: GraphNode;
  /** Short name: `plan_week`, or `Planner.plan_week` for a method. */
  name: string;
  /** Lines where this symbol calls itself (drawn as a tag, not a loop); empty if it doesn't. */
  selfCallLines: number[];
}

/** A call the backend couldn't resolve (`target: null`), drawn as a grey box labelled `callee_text`. */
export interface GhostBox {
  kind: "ghost";
  key: string;
  calleeText: string;
  /** Shortened for the box; the full text is in the tooltip and the details panel. */
  shortText: string;
  caller: GraphNode;
  /** Lines in the caller's file where this call appears. */
  callLines: number[];
}

export type Box = SymbolBox | GhostBox;

export interface DrawnEdge {
  key: string;
  source: string;
  target: string;
  /** Dashed when the call wasn't resolved. */
  resolved: boolean;
  callLines: number[];
}

export interface GraphModel {
  boxes: Box[];
  edges: DrawnEdge[];
  positions: Map<string, { x: number; y: number }>;
  /** Edges left out because an end isn't one of the returned nodes (a backend inconsistency). */
  droppedEdges: number;
  unresolvedCount: number;
  /** Calls kept from the response, drawn or not (resolved, self and unresolved). */
  callCount: number;
}

export function symbolKey(id: number): string {
  return `s${id}`;
}

/** `api.routes.create_plan` → `create_plan`; a method keeps its class: `Planner.plan_week`. */
export function shortName(node: Pick<GraphNode, "qualname" | "kind">): string {
  const parts = node.qualname.split(".");
  const keep = node.kind === "method" ? 2 : 1;
  return parts.slice(-keep).join(".") || node.qualname;
}

export function truncate(text: string, max: number): string {
  const oneLine = text.replace(/\s+/g, " ").trim();
  return oneLine.length > max ? `${oneLine.slice(0, max - 1)}…` : oneLine;
}

export function buildGraphModel(graph: FeatureGraph, options: { showUnresolved: boolean }): GraphModel {
  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  const selfCalls = new Map<number, number[]>();
  const drawn = new Map<string, DrawnEdge>();
  const ghosts = new Map<string, GhostBox>();
  let droppedEdges = 0;
  let unresolvedCount = 0;

  // Several calls from one function to the same callee (different lines) are one arrow.
  const addEdge = (source: string, target: string, resolved: boolean, line: number) => {
    const key = `${source}->${target}${resolved ? "" : ":u"}`;
    const existing = drawn.get(key);
    if (existing) existing.callLines.push(line);
    else drawn.set(key, { key, source, target, resolved, callLines: [line] });
  };

  for (const edge of sortedEdges(graph.edges)) {
    const caller = byId.get(edge.source);
    if (!caller) {
      droppedEdges++;
      continue;
    }
    if (edge.target === null) {
      unresolvedCount++;
      if (!options.showUnresolved) continue;
      const key = `g${caller.id}:${edge.callee_text}`;
      const ghost = ghosts.get(key);
      if (ghost) ghost.callLines.push(edge.call_line);
      else
        ghosts.set(key, {
          kind: "ghost",
          key,
          calleeText: edge.callee_text,
          shortText: truncate(edge.callee_text, MAX_GHOST_TEXT),
          caller,
          callLines: [edge.call_line],
        });
      addEdge(symbolKey(caller.id), key, false, edge.call_line);
      continue;
    }
    if (!byId.has(edge.target)) {
      droppedEdges++;
      continue;
    }
    if (edge.target === edge.source) {
      selfCalls.set(edge.source, [...(selfCalls.get(edge.source) ?? []), edge.call_line]);
      continue;
    }
    addEdge(symbolKey(edge.source), symbolKey(edge.target), edge.resolved, edge.call_line);
  }

  const boxes: Box[] = [
    ...graph.nodes.map((node): SymbolBox => ({
      kind: "symbol",
      key: symbolKey(node.id),
      node,
      name: shortName(node),
      selfCallLines: selfCalls.get(node.id) ?? [],
    })),
    ...ghosts.values(),
  ];
  const edges = [...drawn.values()];
  const callCount = graph.edges.length - droppedEdges;
  return { boxes, edges, positions: layout(boxes, edges), droppedEdges, unresolvedCount, callCount };
}

/** Call-line order, so dagre gets the same input (and the same picture) for the same graph. */
function sortedEdges(edges: GraphEdge[]): GraphEdge[] {
  return [...edges].sort((a, b) => a.source - b.source || a.call_line - b.call_line || a.id - b.id);
}

/** Top-left positions (React Flow's origin) from dagre's centre points. */
function layout(boxes: Box[], edges: DrawnEdge[]): Map<string, { x: number; y: number }> {
  const g = new dagre.graphlib.Graph();
  g.setGraph({ rankdir: "TB", nodesep: 18, ranksep: 44, marginx: 8, marginy: 8 });
  g.setDefaultEdgeLabel(() => ({}));
  for (const box of boxes) g.setNode(box.key, { width: NODE_WIDTH, height: NODE_HEIGHT });
  for (const edge of edges) g.setEdge(edge.source, edge.target);
  dagre.layout(g);

  const positions = new Map<string, { x: number; y: number }>();
  for (const box of boxes) {
    const { x, y } = g.node(box.key);
    positions.set(box.key, { x: x - NODE_WIDTH / 2, y: y - NODE_HEIGHT / 2 });
  }
  return positions;
}

/** Bands as the graph response carries them (F2), for callers that colour by the graph's own bands. */
export function bandsFromGraph(graph: FeatureGraph): Record<number, Band> {
  return Object.fromEntries(graph.nodes.map((node) => [node.id, node.band]));
}

/** Up to this many boxes a graph is ordinary-sized and always opens fitted, whatever the zoom. */
export const LARGE_GRAPH_BOXES = 20;
/** A large graph opens fitted only if that keeps the text at least this big. */
export const MIN_FIT_ZOOM = 0.5;
/** Zoom a large graph opens at (around 9 px text), starting from its entry point. */
export const READ_ZOOM = 0.75;

export interface InitialView {
  viewport: Viewport;
  /** False when a large graph opened at its entry point instead of fitted. */
  whole: boolean;
  /** Zoom that shows the whole graph; the graph's minimum zoom, so Fit View can always reach it. */
  fitZoom: number;
}

/**
 * The first view: the whole graph, fitted, unless it is large (more than LARGE_GRAPH_BOXES boxes)
 * and fitting would shrink it below MIN_FIT_ZOOM. Then it opens at READ_ZOOM with the entry point
 * at the top centre. Same bounds and padding as the Fit View button.
 */
export function initialViewport(
  model: GraphModel,
  width: number,
  height: number,
  fit: Required<Pick<FitViewOptions, "padding" | "maxZoom">>,
): InitialView {
  const points = [...model.positions.values()];
  const minX = Math.min(...points.map((p) => p.x));
  const minY = Math.min(...points.map((p) => p.y));
  const bounds = {
    x: minX,
    y: minY,
    width: Math.max(...points.map((p) => p.x)) + NODE_WIDTH - minX,
    height: Math.max(...points.map((p) => p.y)) + NODE_HEIGHT - minY,
  };
  const whole = getViewportForBounds(bounds, width, height, 0.01, fit.maxZoom, fit.padding);
  if (model.boxes.length <= LARGE_GRAPH_BOXES || whole.zoom >= MIN_FIT_ZOOM) {
    return { viewport: whole, whole: true, fitZoom: whole.zoom };
  }

  const entry = model.boxes.find((box) => box.kind === "symbol" && box.node.is_entry_point) ?? model.boxes[0];
  const at = (entry && model.positions.get(entry.key)) ?? { x: minX, y: minY };
  const zoom = READ_ZOOM;
  return {
    viewport: { zoom, x: width / 2 - (at.x + NODE_WIDTH / 2) * zoom, y: 16 - at.y * zoom },
    whole: false,
    fitZoom: whole.zoom,
  };
}

/** Boxes in reading order (top to bottom, then left to right), which is also the Tab order. */
export function readingOrder(model: GraphModel): Box[] {
  const at = (box: Box) => model.positions.get(box.key) ?? { x: 0, y: 0 };
  return [...model.boxes].sort((a, b) => at(a).y - at(b).y || at(a).x - at(b).x);
}
