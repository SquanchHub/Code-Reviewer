import { Handle, type Node, type NodeProps, Position } from "@xyflow/react";
import { createContext, useContext } from "react";

import type { Band } from "../../api/types.ts";
import { BAND_CLASS, BAND_LABEL } from "../bands.ts";
import type { Box, GhostBox, SymbolBox } from "./model.ts";

// Custom React Flow nodes. Each box is a real <button>, so the graph works with Tab and Enter and
// a screen reader hears a name for it; React Flow's own node focus is turned off in FeatureGraph.
// The buttons have no onClick: a click (or Enter/Space, which fires one) bubbles to React Flow's
// onNodeClick, which does the selecting. Without that handler React Flow turns off pointer events.

export interface BoxData extends Record<string, unknown> {
  box: Box;
  /** Set only when the graph is coloured by mastery (the `bands` prop). */
  band: Band | undefined;
}

// The selection comes through context, not node data: new node objects make React Flow hide and
// re-measure every node, which flickers and drops keyboard focus for a frame.
export const SelectionContext = createContext<{ selected: string | null; detailsId: string }>({
  selected: null,
  detailsId: "",
});

function useSelected(key: string): { selected: boolean; controls: string | undefined } {
  const { selected, detailsId } = useContext(SelectionContext);
  return { selected: selected === key, controls: selected === key ? detailsId : undefined };
}

export type BoxNode = Node<BoxData, "symbol" | "ghost">;

// Hidden anchors for the arrows: calls come in at the top and leave at the bottom.
function Anchors() {
  return (
    <>
      <Handle type="target" position={Position.Top} isConnectable={false} className="fg-handle" />
      <Handle type="source" position={Position.Bottom} isConnectable={false} className="fg-handle" />
    </>
  );
}

export function SymbolNodeView({ data }: NodeProps<BoxNode>) {
  const box = data.box as SymbolBox;
  const { node } = box;
  const { selected, controls } = useSelected(box.key);
  const entryLabel = node.is_entry_point && node.label && node.label !== box.name ? node.label : null;
  const bandClass = data.band ? ` band-${BAND_CLASS[data.band]}` : "";
  const description = [
    box.name,
    node.kind,
    entryLabel ? `entry point ${entryLabel}` : node.is_entry_point ? "entry point" : null,
    `${node.path} line ${node.start_line}`,
    data.band ? `band: ${BAND_LABEL[data.band]}` : null,
    box.selfCallLines.length > 0 ? "calls itself" : null,
  ]
    .filter(Boolean)
    .join(", ");

  return (
    <>
      <Anchors />
      <button
        type="button"
        className={`fg-node fg-symbol${node.is_entry_point ? " fg-entry" : ""}${bandClass}${selected ? " fg-selected" : ""}`}
        aria-pressed={selected}
        aria-controls={controls}
        aria-label={`${description}. Open its lines.`}
        title={node.qualname}
      >
        <span className="fg-node-title">
          <span className="fg-node-name">{box.name}</span>
          {entryLabel && <span className="fg-node-entry">{entryLabel}</span>}
        </span>
        <span className="fg-node-sub">
          <span className="fg-node-loc">
            {node.path}:{node.start_line}
          </span>
          {box.selfCallLines.length > 0 && <span className="fg-node-tag">↻ recursive</span>}
          {data.band && <span className={`fg-node-band pill ${BAND_CLASS[data.band]}`}>{BAND_LABEL[data.band]}</span>}
        </span>
      </button>
    </>
  );
}

export function GhostNodeView({ data }: NodeProps<BoxNode>) {
  const box = data.box as GhostBox;
  const { selected, controls } = useSelected(box.key);
  return (
    <>
      <Anchors />
      <button
        type="button"
        className={`fg-node fg-ghost${selected ? " fg-selected" : ""}`}
        aria-pressed={selected}
        aria-controls={controls}
        aria-label={`Unresolved call ${box.calleeText}, from ${box.caller.qualname}. Show where it is called.`}
        title={box.calleeText}
      >
        <span className="fg-node-title">
          <span className="fg-node-name">{box.shortText}</span>
        </span>
        <span className="fg-node-sub">unresolved, not followed</span>
      </button>
    </>
  );
}
