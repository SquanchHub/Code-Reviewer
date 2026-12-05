// Browser storage Viva writes (answer drafts) uses keys starting with this prefix, so signing out
// or losing the session can remove everything a previous user typed in this tab.
export const STORAGE_PREFIX = "viva:";

/** Remove every `viva:` key from sessionStorage. Never throws (storage may be blocked). */
export function clearVivaSessionStorage(): void {
  try {
    const storage = window.sessionStorage;
    for (let i = storage.length - 1; i >= 0; i--) {
      const key = storage.key(i);
      if (key?.startsWith(STORAGE_PREFIX)) storage.removeItem(key);
    }
  } catch {
    // Storage unavailable: nothing was stored either.
  }
}
