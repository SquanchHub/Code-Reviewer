import { useRef, useState, type DragEvent, type ReactNode } from "react";

import { formatBytes } from "./format.ts";

interface FileDropProps {
  id: string;
  /** Main line, e.g. "Drop your repository .zip here". */
  label: ReactNode;
  hint?: ReactNode;
  /** `accept` for the file picker; dropped files are checked by the caller. */
  accept: string;
  file: File | null;
  onFile: (file: File | null) => void;
  disabled?: boolean;
  compact?: boolean;
  /** Id of the element holding this field's error, for aria-describedby. */
  errorId?: string;
  invalid?: boolean;
}

// Drop zone from the mock-up (`.drop`). The real control is a visually hidden file input, so
// keyboard and screen-reader users get the native picker; the label is the click target.
export default function FileDrop(props: FileDropProps) {
  const { id, label, hint, accept, file, onFile, disabled = false, compact = false, errorId, invalid = false } = props;
  const [dragging, setDragging] = useState(false);
  // dragenter/dragleave fire for every child, so count depth instead of toggling.
  const depth = useRef(0);

  const onDragEnter = (event: DragEvent) => {
    event.preventDefault();
    if (disabled) return;
    depth.current++;
    setDragging(true);
  };
  const onDragLeave = () => {
    depth.current = Math.max(0, depth.current - 1);
    if (depth.current === 0) setDragging(false);
  };
  const onDragOver = (event: DragEvent) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = disabled ? "none" : "copy";
  };
  const onDrop = (event: DragEvent) => {
    event.preventDefault();
    depth.current = 0;
    setDragging(false);
    if (disabled) return;
    const dropped = event.dataTransfer.files[0];
    if (dropped) onFile(dropped);
  };

  const classes = ["drop", "file-drop"];
  if (compact) classes.push("compact");
  if (dragging) classes.push("dragging");
  if (invalid) classes.push("invalid");
  if (disabled) classes.push("disabled");

  return (
    <div
      className={classes.join(" ")}
      onDragEnter={onDragEnter}
      onDragLeave={onDragLeave}
      onDragOver={onDragOver}
      onDrop={onDrop}
    >
      <input
        id={id}
        type="file"
        className="sr-only"
        accept={accept}
        disabled={disabled}
        aria-invalid={invalid || undefined}
        aria-describedby={errorId}
        onChange={(event) => {
          const picked = event.target.files?.[0] ?? null;
          // Clear so picking the same file again (after fixing it) still fires onChange.
          event.target.value = "";
          if (picked) onFile(picked);
        }}
      />
      <label htmlFor={id} className="file-drop-label">
        {label}
        {hint && <span className="file-drop-hint">{hint}</span>}
      </label>
      {file && (
        <p className="file-drop-selected">
          <span className="chip">{file.name}</span> <span className="muted">{formatBytes(file.size)}</span>{" "}
          <button type="button" className="btn ghost small" disabled={disabled} onClick={() => onFile(null)}>
            Remove<span className="sr-only"> {file.name}</span>
          </button>
        </p>
      )}
    </div>
  );
}
