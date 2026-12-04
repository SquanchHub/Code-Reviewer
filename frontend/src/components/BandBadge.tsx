import type { ReactNode } from "react";

import type { Band } from "../api/types.ts";
import { BAND_CLASS, BAND_LABEL, NOT_SCORED_LABEL } from "./bands.ts";

interface BandBadgeProps {
  /** `null` renders "not scored". */
  band: Band | null;
  /** Overrides the default label, e.g. "2 weak" or "Partial". */
  children?: ReactNode;
}

export default function BandBadge({ band, children }: BandBadgeProps) {
  const cls = band === null ? "notyet" : BAND_CLASS[band];
  const label = band === null ? NOT_SCORED_LABEL : BAND_LABEL[band];
  return <span className={`pill ${cls}`}>{children ?? label}</span>;
}
