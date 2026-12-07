import { STORAGE_PREFIX } from "../../auth/storage.ts";

// Answer drafts, kept per user, session and question so a reload or a model outage doesn't lose
// what the student typed. sessionStorage is per tab; AuthProvider clears every `viva:` key on
// sign-out and on a 401, and the review clears a session's drafts once that session has ended.

const DRAFT_PREFIX = `${STORAGE_PREFIX}answer-draft:`;

function sessionPrefix(userId: number, sessionId: number): string {
  return `${DRAFT_PREFIX}${userId}:${sessionId}:`;
}

export function readDraft(userId: number, sessionId: number, questionId: number): string {
  try {
    return window.sessionStorage.getItem(sessionPrefix(userId, sessionId) + questionId) ?? "";
  } catch {
    return "";
  }
}

export function writeDraft(userId: number, sessionId: number, questionId: number, text: string): void {
  const key = sessionPrefix(userId, sessionId) + questionId;
  try {
    if (text) window.sessionStorage.setItem(key, text);
    else window.sessionStorage.removeItem(key);
  } catch {
    // Storage blocked or full: the draft stays in memory only.
  }
}

export function clearDraft(userId: number, sessionId: number, questionId: number): void {
  writeDraft(userId, sessionId, questionId, "");
}

export function clearSessionDrafts(userId: number, sessionId: number): void {
  const prefix = sessionPrefix(userId, sessionId);
  try {
    for (let i = window.sessionStorage.length - 1; i >= 0; i--) {
      const key = window.sessionStorage.key(i);
      if (key?.startsWith(prefix)) window.sessionStorage.removeItem(key);
    }
  } catch {
    // Nothing to clean up if storage is unavailable.
  }
}
