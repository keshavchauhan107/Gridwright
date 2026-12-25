/**
 * Port of the React original's `canvas/ElementHoverLabel.tsx`.
 *
 * Floating name tag that follows the hovered element on the canvas. Reads
 * the hover signal published by `installHoverHighlight` (`hover-bus.ts`) and
 * locates the element's `<g>` via the DOM (so it tracks pan, zoom, and live
 * drags without re-rendering). Shows `name (kind)` or just `id` for unnamed
 * elements.
 *
 * Like the original it is `position: fixed` inside an `.ole-root.ole-portal`
 * wrapper (the original portals that wrapper to `<body>`; here it is rendered
 * in place inside the editor, which has no transformed ancestor, so `fixed`
 * still positions against the window and escapes the editor's overflow). The
 * element lookup is scoped to this editor (a page may also hold viewers).
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  computed,
  effect,
  inject,
  signal,
} from '@angular/core';
import { libraryById } from '../../core/element-library';
import type { ElementId } from '../../core/model';
import { getHoverElement, subscribeHoverElement } from '../../core/canvas/hover-bus';
import { select } from '../store/store-signal';
import { SldI18n } from '../i18n/i18n.service';

interface Anchor {
  top: number;
  left: number;
}

const GAP_PX = 10;
const SHOW_DELAY_MS = 100;

// Coarse-pointer / no-hover devices (touch) get no hover tooltip — there's
// no equivalent gesture for "hover an element to see its name" on touch.
function isCoarsePointer(): boolean {
  if (typeof window === 'undefined' || !window.matchMedia) return false;
  return window.matchMedia('(hover: none), (pointer: coarse)').matches;
}

function cssEscape(s: string): string {
  return s.replace(/(["\\])/g, '\\$1');
}

@Component({
  selector: 'sld-element-hover-label',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (info(); as i) {
      <div class="ole-root ole-portal">
        <div
          role="tooltip"
          class="ole-glass pointer-events-none fixed z-[100] flex items-center gap-1.5 rounded-md border border-border px-2 py-1 text-[11px] leading-snug shadow-md"
          [style.top.px]="anchor()?.top ?? -9999"
          [style.left.px]="anchor()?.left ?? -9999"
          [style.opacity]="anchor() ? 1 : 0"
          style="transition: opacity 80ms ease-out"
        >
          <span class="font-medium text-foreground">{{ i.display }}</span>
          @if (i.showId) {
            <span class="font-mono text-[10px] text-muted-foreground">{{ i.id }}</span>
          }
          <span class="text-muted-foreground/80">·</span>
          <span class="text-muted-foreground">{{ i.subtitle }}</span>
        </div>
      </div>
    }
  `,
})
export class SldElementHoverLabel {
  private readonly i18n = inject(SldI18n);
  private readonly hostEl = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;

  private readonly hoverId = signal<ElementId | null>(getHoverElement());
  private readonly shown = signal(false);
  protected readonly anchor = signal<Anchor | null>(null);
  private readonly coarse = isCoarsePointer();

  private readonly elements = select((s) => s.diagram.elements);
  // Look up the element name + kind for the current hover.
  private readonly element = computed(() => {
    const id = this.hoverId();
    if (!id) return null;
    return this.elements().find((e) => e.id === id) ?? null;
  });

  protected readonly info = computed(() => {
    if (this.coarse) return null;
    const hoverId = this.hoverId();
    const el = this.element();
    if (!this.shown() || !hoverId || !el) return null;
    const lib = libraryById[el.kind];
    // Localised: `lib.name` is the Chinese source string, which every locale
    // used to see here.
    const subtitle = lib ? this.i18n.lib(`${lib.id}.name`, lib.name) : el.kind;
    return {
      id: el.id,
      display: el.name ?? el.id,
      showId: !!el.name && el.name !== el.id,
      subtitle,
    };
  });

  constructor() {
    const destroyRef = inject(DestroyRef);
    destroyRef.onDestroy(subscribeHoverElement((id) => this.hoverId.set(id)));

    // The hover signal can flicker as the cursor crosses element edges. The
    // delayed-show smooths that out without making the tooltip feel laggy on
    // a steady hover.
    effect((onCleanup) => {
      const hoverId = this.hoverId();
      // Hide first whenever the target changes — keeps the tooltip from
      // teleporting between elements during fast cursor sweeps. The new label
      // re-appears only after the cursor settles on `hoverId` for SHOW_DELAY_MS.
      this.shown.set(false);
      this.anchor.set(null);
      if (!hoverId) return;
      const timer = window.setTimeout(() => this.shown.set(true), SHOW_DELAY_MS);
      onCleanup(() => window.clearTimeout(timer));
    });

    // Reposition each frame while shown — handles pan/zoom/drag without
    // re-rendering.
    effect((onCleanup) => {
      const hoverId = this.hoverId();
      if (this.coarse || !this.shown() || !hoverId) return;
      let raf = 0;
      let lastTop = -1;
      let lastLeft = -1;
      const tick = () => {
        // Scoped to this editor (the shell this label sits in).
        const scope: ParentNode = this.hostEl.parentElement ?? document;
        const node = scope.querySelector(`[data-element-id="${cssEscape(hoverId)}"]`);
        const tip = this.hostEl.querySelector<HTMLElement>('[role="tooltip"]');
        if (node && tip) {
          const r = node.getBoundingClientRect();
          // Default below so we don't collide with the contextual toolbar
          // (which prefers above the selection); flip up only when there's
          // no room below.
          let top = r.bottom + GAP_PX;
          if (top + tip.offsetHeight > window.innerHeight - 4) {
            top = r.top - tip.offsetHeight - GAP_PX;
          }
          let left = r.left + r.width / 2 - tip.offsetWidth / 2;
          left = Math.max(4, Math.min(left, window.innerWidth - tip.offsetWidth - 4));
          if (top !== lastTop || left !== lastLeft) {
            this.anchor.set({ top, left });
            lastTop = top;
            lastLeft = left;
          }
        }
        raf = requestAnimationFrame(tick);
      };
      raf = requestAnimationFrame(tick);
      onCleanup(() => cancelAnimationFrame(raf));
    });
  }
}
