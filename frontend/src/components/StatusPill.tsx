import type { RepoStatus, SessionStatus } from "../api/types.ts";

export type AccountStatus = "deactivated";
export type FlagStatus = "open" | "upheld" | "changed";
export type PillStatus = RepoStatus | SessionStatus | AccountStatus | FlagStatus;

// Reuses the band pill colours: green = done/ok, amber = in progress, red = failed, grey = idle.
const STATUS_PILL: Record<PillStatus, { cls: string; label: string }> = {
  queued: { cls: "notyet", label: "queued" },
  scrubbing: { cls: "partial", label: "scrubbing secrets" },
  parsing: { cls: "partial", label: "parsing" },
  ready: { cls: "strong", label: "ready" },
  failed: { cls: "weak", label: "failed" },
  active: { cls: "strong", label: "active" },
  ended: { cls: "notyet", label: "ended" },
  deactivated: { cls: "notyet", label: "deactivated" },
  open: { cls: "partial", label: "open" },
  upheld: { cls: "notyet", label: "upheld" },
  changed: { cls: "strong", label: "changed" },
};

export default function StatusPill({ status }: { status: PillStatus }) {
  const { cls, label } = STATUS_PILL[status];
  return <span className={`pill ${cls}`}>{label}</span>;
}
