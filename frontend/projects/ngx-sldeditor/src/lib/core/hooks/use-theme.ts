export type Theme = 'light' | 'dark';

const STORAGE_KEY = 'ole-theme';

function readStored(): Theme | null {
  try {
    const v = window.localStorage.getItem(STORAGE_KEY);
    return v === 'light' || v === 'dark' ? v : null;
  } catch {
    return null;
  }
}

function persist(theme: Theme): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // ignore quota / disabled storage
  }
}

function systemPrefersDark(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: dark)').matches
  );
}

/**
 * Resolve the theme to apply at startup. Exported so that `src/demo/main.tsx`
 * can apply the class before React mounts and avoid FOUC.
 *
 * Falls back to the OS `prefers-color-scheme` when no stored preference exists.
 */
export function getInitialTheme(): Theme {
  if (typeof window === 'undefined') return 'light';
  return readStored() ?? (systemPrefersDark() ? 'dark' : 'light');
}

/**
 * Where the `dark` class goes. The React original always toggles it on
 * `<html>`; the Angular port defaults to the same but lets the host scope it
 * to the editor root (`provideSldEditor({ themeTarget: 'root' })`).
 */
let themeTarget: 'document' | 'root' = 'document';
export function setThemeTarget(t: 'document' | 'root'): void {
  themeTarget = t;
}
export function getThemeTarget(): 'document' | 'root' {
  return themeTarget;
}

/** Reflect a `Theme` value onto `<html>`'s class list (or onto `root`). */
export function applyTheme(theme: Theme, root?: HTMLElement | null): void {
  if (typeof document === 'undefined') return;
  if (themeTarget === 'root' && root) {
    root.classList.toggle('dark', theme === 'dark');
    return;
  }
  document.documentElement.classList.toggle('dark', theme === 'dark');
}

/** Persist an explicit user choice (the toolbar toggle). */
export function persistTheme(theme: Theme): void {
  persist(theme);
}

/** Stored explicit choice, or null when the OS preference is followed. */
export function storedTheme(): Theme | null {
  return readStored();
}
