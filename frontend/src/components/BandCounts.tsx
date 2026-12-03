import { BANDS, type BandCounts as Counts } from "../api/types.ts";
import BandBadge from "./BandBadge.tsx";
import { BAND_LABEL } from "./bands.ts";

interface BandCountsProps {
  counts: Counts;
  /** Leave out bands with a count of 0. */
  hideZero?: boolean;
}

// Counts per band only. There is never a single readiness number or percentage (spec
// "Changes from the proposal"): bands come from AI scoring and can be wrong.
export default function BandCounts({ counts, hideZero = false }: BandCountsProps) {
  const shown = BANDS.filter((band) => !hideZero || counts[band] > 0);
  const summary = BANDS.map((band) => `${counts[band]} ${BAND_LABEL[band]}`).join(", ");

  if (shown.length === 0) {
    return <span className="muted">No functions scored yet</span>;
  }
  return (
    <span className="band-counts" role="group" aria-label={`Functions by band: ${summary}`}>
      {shown.map((band) => (
        <BandBadge key={band} band={band}>
          {counts[band]} {BAND_LABEL[band]}
        </BandBadge>
      ))}
    </span>
  );
}
