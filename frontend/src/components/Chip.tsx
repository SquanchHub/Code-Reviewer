import type { ReactNode } from "react";

import type { Role } from "../api/types.ts";

/** `code` is the default monospace chip (courses, file:line); role tones match the mock-up badges. */
export type ChipTone = "code" | Role;

interface ChipProps {
  tone?: ChipTone;
  title?: string;
  children: ReactNode;
}

export default function Chip({ tone = "code", title, children }: ChipProps) {
  return (
    <span className={tone === "code" ? "chip" : `chip chip-${tone}`} title={title}>
      {children}
    </span>
  );
}
