/**
 * Port of the React original's `canvas/BusHandles.tsx`.
 *
 * Stretch handles for the selected bus. Two `<circle>` grips at the bus's
 * endpoints. Dragging a grip updates the bus's `span`, and — for the
 * trailing grip — shifts `at` so the opposite end stays fixed visually.
 *
 * Handles capture pointer events themselves; SelectTool sees the drag start
 * on a non-element target and won't try to also move the bus body.
 *
 * Port note: the grips' listeners are native (Angular) listeners, so unlike
 * React's root-delegated handlers they run *before* the canvas host's tool
 * listeners, and `stopPropagation()` keeps the press from reaching them at
 * all. SelectTool ignores `.ole-bus-handle` presses anyway, so the outcome is
 * the same.
 */

import { ChangeDetectionStrategy, Component, computed, effect } from '@angular/core';
import type { BusId } from '../../../core/model';
import { getViewportApi } from '../../../core/canvas/viewport-bus';
import { isSnapEnabled, GRID_SIZE } from '../../../core/canvas/grid';
import { injectEditorStore, select } from '../../store/store-signal';

const MIN_SPAN = 20;

interface HandleVm {
  x: number;
  y: number;
  busId: BusId;
  side: 'start' | 'end';
  axis: 'x' | 'y';
}

interface Drag {
  pointerId: number;
  startSpan: number;
  startAt: [number, number];
  startSvg: [number, number];
}

@Component({
  selector: 'g[sld-bus-handles]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (handles(); as hs) {
      <svg:g class="ole-bus-handles" pointer-events="auto">
        @for (h of hs; track h.side) {
          <svg:circle
            class="ole-bus-handle"
            [attr.cx]="h.x"
            [attr.cy]="h.y"
            r="5"
            [attr.data-handle]="h.side"
            (pointerdown)="onPointerDown($event, h)"
            (pointermove)="onPointerMove($event, h)"
            (pointerup)="onPointerUp($event, h)"
            (pointercancel)="onPointerUp($event, h)"
          />
        }
      </svg:g>
    }
  `,
})
export class SldBusHandles {
  private readonly store = injectEditorStore();
  private readonly selection = select((s) => s.selection);
  private readonly internal = select((s) => s.internal);
  /** Per-grip drag state (the original's per-`Handle` `dragRef`). */
  private readonly drags: Record<'start' | 'end', Drag | null> = { start: null, end: null };

  protected readonly handles = computed<HandleVm[] | null>(() => {
    const selection = this.selection();
    if (selection.length !== 1) return null;
    const id = selection[0];
    const rb = this.internal().buses.get(id);
    if (!rb) return null;

    const { axis, at, span } = rb.geometry;
    const half = span / 2;
    const startWorld: [number, number] =
      axis === 'x' ? [at[0] - half, at[1]] : [at[0], at[1] - half];
    const endWorld: [number, number] =
      axis === 'x' ? [at[0] + half, at[1]] : [at[0], at[1] + half];
    return [
      { x: startWorld[0], y: startWorld[1], busId: id, side: 'start', axis },
      { x: endWorld[0], y: endWorld[1], busId: id, side: 'end', axis },
    ];
  });

  constructor() {
    // Grips unmount with the overlay; drop their drag state with them.
    effect(() => {
      if (this.handles() === null) this.drags.start = this.drags.end = null;
    });
  }

  protected onPointerDown(e: PointerEvent, h: HandleVm): void {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    const viewport = getViewportApi();
    if (!viewport) return;
    const rb = this.store.getState().internal.buses.get(h.busId);
    if (!rb) return;
    this.drags[h.side] = {
      pointerId: e.pointerId,
      startSpan: rb.geometry.span,
      startAt: [...rb.geometry.at],
      startSvg: viewport.screenToSvg(e.clientX, e.clientY),
    };
    (e.target as SVGCircleElement).setPointerCapture(e.pointerId);
  }

  protected onPointerMove(e: PointerEvent, h: HandleVm): void {
    const drag = this.drags[h.side];
    const viewport = getViewportApi();
    if (!drag || e.pointerId !== drag.pointerId || !viewport) return;
    const { axis, side, busId } = h;
    const cur = viewport.screenToSvg(e.clientX, e.clientY);
    const dRaw = axis === 'x' ? cur[0] - drag.startSvg[0] : cur[1] - drag.startSvg[1];
    const d = isSnapEnabled() ? Math.round(dRaw / GRID_SIZE) * GRID_SIZE : dRaw;

    const span = drag.startSpan + (side === 'end' ? d : -d);
    if (span < MIN_SPAN) return;
    const at: [number, number] =
      axis === 'x'
        ? [drag.startAt[0] + d / 2, drag.startAt[1]]
        : [drag.startAt[0], drag.startAt[1] + d / 2];

    this.store.getState().updateBus(busId, { span, at });
  }

  protected onPointerUp(e: PointerEvent, h: HandleVm): void {
    const drag = this.drags[h.side];
    if (!drag || e.pointerId !== drag.pointerId) return;
    const el = e.target as SVGCircleElement;
    if (el.hasPointerCapture(e.pointerId)) {
      el.releasePointerCapture(e.pointerId);
    }
    this.drags[h.side] = null;
  }
}
