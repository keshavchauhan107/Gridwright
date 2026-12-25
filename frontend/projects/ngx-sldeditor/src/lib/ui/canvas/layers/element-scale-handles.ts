/**
 * Port of the React original's `canvas/ElementScaleHandles.tsx`.
 *
 * Corner grips that resize the selected symbol — the same gesture every
 * drawing tool uses. Drag any corner and the symbol grows or shrinks
 * continuously (no steps), with wires, terminals and its label following live.
 * Near 100% the size catches on 100% so the original size is easy to get back
 * to.
 *
 * The size follows the pointer's distance from the OPPOSITE corner, like
 * resizing a box anywhere else — the full diagonal gives every corner the same,
 * fine-grained feel. (Measuring from the placement anchor instead was the first
 * attempt: a transformer's anchor sits at its bottom pin, a few units from the
 * bottom corners, so a 40-pixel drag there jumped straight to 400%.) The
 * symbol itself still grows about its anchor, so it stays in its column and
 * its pins stay on the wiring it already lines up with.
 *
 * Single-target, like the annotation grips: a multi-selection shows none.
 * Pointer events are captured by the grip itself; the grips reuse
 * `.ole-annotation-handle`, which SelectTool already ignores, so grabbing one
 * never starts a move or clears the selection.
 *
 * The drag goes through `previewPlacement` and closes with `endGesture`, so
 * the whole drag is ONE undo entry and Escape-less cancels (pointercancel)
 * roll back to the size it had.
 */

import { ChangeDetectionStrategy, Component, computed, effect, signal } from '@angular/core';
import { transformPoint } from '../../../core/compiler';
import { SYMBOL_SCALE_MAX, SYMBOL_SCALE_MIN } from '../../../core/model';
import { getViewportApi } from '../../../core/canvas/viewport-bus';
import { injectEditorStore, select } from '../../store/store-signal';

const HANDLE_SIZE = 7;
/** Within this of 1.0 the size catches on 100%. */
const SNAP_TO_ONE = 0.05;

interface GripVm {
  i: number;
  id: string;
  pos: [number, number];
  x: number;
  y: number;
  cursor: string;
  opposite: [number, number];
  scale: number;
}

interface Drag {
  pointerId: number;
  startScale: number;
  startDist: number;
  opposite: [number, number];
}

@Component({
  selector: 'g[sld-element-scale-handles]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (grips(); as gs) {
      <svg:g class="ole-element-scale-handles" pointer-events="auto">
        @for (g of gs; track g.i) {
          <svg:rect
            class="ole-annotation-handle ole-element-scale-handle"
            [attr.x]="g.x"
            [attr.y]="g.y"
            [attr.width]="handleSize"
            [attr.height]="handleSize"
            [style.cursor]="g.cursor"
            (pointerdown)="onPointerDown($event, g)"
            (pointermove)="onPointerMove($event, g)"
            (pointerup)="finish($event, g, true)"
            (pointercancel)="finish($event, g, false)"
          />
        }
        @if (live(); as l) {
          <svg:text
            class="ole-element-scale-readout"
            [attr.x]="l.at[0]"
            [attr.y]="l.at[1]"
            text-anchor="middle"
          >{{ round(l.scale * 100) }}%</svg:text>
        }
      </svg:g>
    }
  `,
})
export class SldElementScaleHandles {
  private readonly store = injectEditorStore();
  private readonly selection = select((s) => s.selection);
  private readonly internal = select((s) => s.internal);
  private readonly readOnly = select((s) => s.readOnly);
  protected readonly live = signal<{ scale: number; at: [number, number] } | null>(null);
  protected readonly handleSize = HANDLE_SIZE;
  protected readonly round = Math.round;
  /** Per-grip drag state (the original's per-`ScaleGrip` `drag` ref). */
  private readonly drags = new Map<number, Drag>();

  protected readonly grips = computed<GripVm[] | null>(() => {
    const selection = this.selection();
    const internal = this.internal();
    if (this.readOnly() || selection.length !== 1) return null;
    const id = selection[0];
    const re = internal.elements.get(id);
    const place = internal.layout.get(id);
    if (!re?.libraryDef || !place) return null;
    const vb = re.libraryDef.viewBox.trim().split(/\s+/).map(Number);
    if (vb.length !== 4 || vb.some((n) => Number.isNaN(n))) return null;

    const [x, y, w, h] = vb;
    const corners = (
      [
        [x, y],
        [x + w, y],
        [x + w, y + h],
        [x, y + h],
      ] as [number, number][]
    ).map((c) => transformPoint(c, place));
    const minX = Math.min(...corners.map((c) => c[0]));
    const maxX = Math.max(...corners.map((c) => c[0]));
    const minY = Math.min(...corners.map((c) => c[1]));
    const maxY = Math.max(...corners.map((c) => c[1]));
    const box: [number, number][] = [
      [minX, minY],
      [maxX, minY],
      [maxX, maxY],
      [minX, maxY],
    ];
    const cursors = ['nwse-resize', 'nesw-resize', 'nwse-resize', 'nesw-resize'];

    return box.map((pos, i) => ({
      i,
      id,
      pos,
      x: pos[0] - HANDLE_SIZE / 2,
      y: pos[1] - HANDLE_SIZE / 2,
      cursor: cursors[i],
      opposite: box[(i + 2) % 4],
      scale: place.scale ?? 1,
    }));
  });

  constructor() {
    // Grips unmount with the overlay; drop their drag state with them.
    effect(() => {
      if (this.grips() === null) this.drags.clear();
    });
  }

  protected onPointerDown(e: PointerEvent, g: GripVm): void {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    const viewport = getViewportApi();
    if (!viewport) return;
    const p = viewport.screenToSvg(e.clientX, e.clientY);
    const d = Math.hypot(p[0] - g.opposite[0], p[1] - g.opposite[1]);
    if (d < 1) return; // degenerate (zero-size) symbol
    this.drags.set(g.i, {
      pointerId: e.pointerId,
      startScale: g.scale,
      startDist: d,
      opposite: g.opposite,
    });
    (e.target as SVGRectElement).setPointerCapture(e.pointerId);
  }

  protected onPointerMove(e: PointerEvent, g: GripVm): void {
    const drag = this.drags.get(g.i);
    const viewport = getViewportApi();
    if (!drag || e.pointerId !== drag.pointerId || !viewport) return;
    const p = viewport.screenToSvg(e.clientX, e.clientY);
    const d = Math.hypot(p[0] - drag.opposite[0], p[1] - drag.opposite[1]);
    let s = (drag.startScale * d) / drag.startDist;
    s = Math.min(SYMBOL_SCALE_MAX, Math.max(SYMBOL_SCALE_MIN, s));
    s = Math.round(s * 100) / 100;
    if (Math.abs(s - 1) < SNAP_TO_ONE) s = 1;
    this.store.getState().previewPlacement(g.id, { scale: s });
    this.live.set({ scale: s, at: [p[0], p[1] - 10] });
  }

  protected finish(e: PointerEvent, g: GripVm, commit: boolean): void {
    const drag = this.drags.get(g.i);
    if (!drag || e.pointerId !== drag.pointerId) return;
    this.drags.delete(g.i);
    const el = e.target as SVGRectElement;
    if (el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId);
    this.live.set(null);
    this.store.getState().endGesture(commit);
  }
}
