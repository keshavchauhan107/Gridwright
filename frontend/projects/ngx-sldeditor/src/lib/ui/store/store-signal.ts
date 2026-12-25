/**
 * Zustand → Angular signals bridge.
 *
 * The core (store, tools, compiler) is the React original's code running on
 * `zustand/vanilla`. Angular components never subscribe to zustand by hand:
 * they call `select(s => …)` (the analogue of React's `useEditorStore(sel)`)
 * and get a read-only signal that updates only when the selected slice
 * changes (`Object.is` by default, like zustand's own selector hook).
 */

import {
  DestroyRef,
  InjectionToken,
  inject,
  signal,
  type Signal,
  type ValueEqualityFn,
} from '@angular/core';
import type { StoreApi } from 'zustand/vanilla';
import { useEditorStore, type EditorState } from '../../core/store';
import { EMPTY_RUNTIME, type RuntimeSnapshot } from '../../core/runtime/runtime-context';

/**
 * Which editor store a canvas reads. Defaults to the editor singleton
 * (`useEditorStore`); `<sld-viewer>` provides a private, non-persisted store
 * so several viewers can share a page with an editor. Mirrors the React
 * original's `EditorStoreContext`.
 */
export const SLD_EDITOR_STORE = new InjectionToken<StoreApi<EditorState>>('SLD_EDITOR_STORE', {
  providedIn: 'root',
  factory: () => useEditorStore,
});

/**
 * Live-data "props channel" between `<sld-viewer>` and the canvas layers.
 * The editor never provides it, so layers see `EMPTY_RUNTIME`. Mirrors the
 * React original's `RuntimeContext`.
 */
export const SLD_RUNTIME = new InjectionToken<Signal<RuntimeSnapshot>>('SLD_RUNTIME', {
  providedIn: 'root',
  factory: () => signal(EMPTY_RUNTIME).asReadonly(),
});

/** Subscribe a signal to any zustand vanilla store. Must run in an injection context. */
export function fromStore<S, T>(
  store: StoreApi<S>,
  selector: (s: S) => T,
  equal: ValueEqualityFn<T> = Object.is,
): Signal<T> {
  const sig = signal<T>(selector(store.getState()), { equal });
  const unsub = store.subscribe((s) => sig.set(selector(s)));
  inject(DestroyRef).onDestroy(unsub);
  return sig.asReadonly();
}

/** The store for the current canvas (singleton or a viewer's private one). */
export function injectEditorStore(): StoreApi<EditorState> {
  return inject(SLD_EDITOR_STORE);
}

/**
 * `useCanvasStore(selector)` for Angular: a signal over the injected editor
 * store. Must run in an injection context (field initialiser / constructor).
 */
export function select<T>(
  selector: (s: EditorState) => T,
  equal: ValueEqualityFn<T> = Object.is,
): Signal<T> {
  return fromStore(inject(SLD_EDITOR_STORE), selector, equal);
}

/** Shallow equality for arrays / plain objects (zustand's `useShallow`). */
export function shallowEqual<T>(a: T, b: T): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false;
  if (Array.isArray(a)) {
    if (!Array.isArray(b) || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (!Object.is(a[i], b[i])) return false;
    return true;
  }
  const ka = Object.keys(a as object);
  const kb = Object.keys(b as object);
  if (ka.length !== kb.length) return false;
  for (const k of ka) {
    if (!Object.is((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k])) return false;
  }
  return true;
}

/** The live-data snapshot for the current canvas (empty in the editor). */
export function injectRuntime(): Signal<RuntimeSnapshot> {
  return inject(SLD_RUNTIME);
}
