/**
 * Open/close state for the chrome's dropdowns and flyouts — the outside-press
 * / Esc dismissal the original's `UpwardPopover` and the File / Export menus
 * each implemented by hand. One instance per component; `K` names the menus
 * it owns (only one is open at a time).
 *
 * Must be created in an injection context (field initialiser).
 */

import { ElementRef, effect, inject, signal, type Signal } from '@angular/core';

export interface FixedPos {
  top?: number;
  bottom?: number;
  left?: number;
  right?: number;
}

export interface Popover<K extends string> {
  readonly open: Signal<K | null>;
  /** Position for a flyout opened with `toggleAt` (fixed, viewport coords). */
  readonly pos: Signal<FixedPos | null>;
  isOpen(k: K): boolean;
  toggle(k: K): void;
  /**
   * Toggle a flyout next to `trigger` (beside a vertical rail): to the right
   * of it, or to the left when the trigger sits in the right half of the
   * window (RTL rail). Grows upwards when the trigger is in the lower half.
   */
  toggleAt(k: K, trigger: HTMLElement, gap?: number): void;
  close(): void;
}

export function createPopover<K extends string>(
  opts: { persistent?: () => boolean } = {},
): Popover<K> {
  const host = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;
  const open = signal<K | null>(null);
  const pos = signal<FixedPos | null>(null);
  const close = () => open.set(null);

  effect((onCleanup) => {
    if (!open()) return;
    const onDown = (e: PointerEvent) => {
      if (opts.persistent?.()) return;
      if (!host.contains(e.target as Node)) close();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') close();
    };
    document.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey);
    window.addEventListener('resize', close);
    onCleanup(() => {
      document.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', close);
    });
  });

  return {
    open: open.asReadonly(),
    pos: pos.asReadonly(),
    isOpen: (k) => open() === k,
    toggle: (k) => open.update((cur) => (cur === k ? null : k)),
    toggleAt: (k, trigger, gap = 10) => {
      if (open() === k) {
        close();
        return;
      }
      const r = trigger.getBoundingClientRect();
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      const p: FixedPos = {};
      if (r.left + r.width / 2 > vw / 2) p.right = vw - r.left + gap;
      else p.left = r.right + gap;
      if (r.top + r.height / 2 > vh / 2) p.bottom = Math.max(8, vh - r.bottom);
      else p.top = Math.max(8, r.top);
      pos.set(p);
      open.set(k);
    },
    close,
  };
}
