import { useEffect, useState } from "react";

// The review timer. The server's `elapsed_s` is the truth; between syncs the page counts on with
// performance.now(), which is monotonic and needs no timezone handling of `started_at`.

/** One server reading of `elapsed_s`, taken at `at` (performance.now()). */
export interface ClockSync {
  elapsedS: number;
  at: number;
}

/** Seconds left in the budget (never below 0), or null before the first sync. */
export function useRemainingSeconds(budgetS: number | null, sync: ClockSync | null, running: boolean): number | null {
  const [now, setNow] = useState(() => performance.now());
  const left = budgetS === null || sync === null ? null : remaining(budgetS, sync, running ? now : sync.at);
  const ticking = running && left !== null && left > 0;

  useEffect(() => {
    if (!ticking) return;
    setNow(performance.now());
    const timer = window.setInterval(() => setNow(performance.now()), 1000);
    return () => window.clearInterval(timer);
  }, [ticking, sync]);

  return left;
}

function remaining(budgetS: number, sync: ClockSync, now: number): number {
  // `now` can trail a fresh sync by up to a tick; never count backwards.
  const elapsed = sync.elapsedS + Math.max(0, now - sync.at) / 1000;
  return Math.max(0, budgetS - elapsed);
}

/** "8:32", or "1:05:00" from an hour up. Rounds up, so 0:00 means the time is really up. */
export function formatClock(seconds: number): string {
  const total = Math.ceil(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}
