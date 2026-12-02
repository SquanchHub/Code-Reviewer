import { useEffect, useRef, useState } from 'react';

// Polling for a pending AI answer (docs/design-rag.md §6.7).
export const AI_POLL_INTERVAL_MS = 3000;
export const AI_POLL_MAX_MS = 300000;

/**
 * Re-fetches the thread every AI_POLL_INTERVAL_MS while `pending` is true.
 * Stops when `pending` turns false (a terminal attempt), when the page is left
 * or `threadKey` changes (cleanup cancels the timer), or after AI_POLL_MAX_MS
 * for this thread. Returns true once that time limit has been reached.
 */
export function useAiPolling(
  pending: boolean,
  threadKey: string,
  reload: () => Promise<unknown>
): boolean {
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const started = useRef<{ key: string; at: number } | null>(null);
  const [tick, setTick] = useState(0);
  const [timedOut, setTimedOut] = useState(false);

  useEffect(() => {
    started.current = null;
    setTimedOut(false);
  }, [threadKey]);

  useEffect(() => {
    if (!pending) return;
    if (started.current?.key !== threadKey) {
      started.current = { key: threadKey, at: Date.now() };
    }
    if (Date.now() - started.current.at >= AI_POLL_MAX_MS) {
      setTimedOut(true);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        await reloadRef.current();
      } catch {
        // A failed poll is retried on the next tick, until the time limit.
      }
      if (!cancelled) setTick((t) => t + 1);
    }, AI_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [pending, threadKey, tick]);

  return timedOut;
}
