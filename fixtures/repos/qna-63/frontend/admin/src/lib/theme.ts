import { useSyncExternalStore } from 'react';

// The inline script in index.html applies the theme before first paint; keep
// its storage key and fallback in step with this module.
export type Theme = 'light' | 'dark';

const STORAGE_KEY = 'qna-theme';
const systemDark = window.matchMedia('(prefers-color-scheme: dark)');
const listeners = new Set<() => void>();

function savedTheme(): Theme | null {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    return value === 'light' || value === 'dark' ? value : null;
  } catch {
    return null;
  }
}

function systemTheme(): Theme {
  return systemDark.matches ? 'dark' : 'light';
}

function currentTheme(): Theme {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
}

function applyTheme(theme: Theme) {
  document.documentElement.dataset.theme = theme;
  listeners.forEach((notify) => notify());
}

// Follow the OS until the user picks a theme; keep other tabs in sync.
systemDark.addEventListener('change', () => {
  if (!savedTheme()) applyTheme(systemTheme());
});
window.addEventListener('storage', (e) => {
  if (e.key === STORAGE_KEY) applyTheme(savedTheme() ?? systemTheme());
});

export function setTheme(theme: Theme) {
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // Storage blocked: the choice still applies for this page view.
  }
  applyTheme(theme);
}

function subscribe(notify: () => void) {
  listeners.add(notify);
  return () => listeners.delete(notify);
}

export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, currentTheme);
}
