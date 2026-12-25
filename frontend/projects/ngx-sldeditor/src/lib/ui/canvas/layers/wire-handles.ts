/**
 * Port of the React original's `canvas/WireHandles.tsx`.
 *
 * Edit affordances for the selected wire's polyline path.
 *
 * Two handle kinds:
 *  - Vertex handle (filled): drag a corner; adjacent segments are
 *    synced to stay axis-aligned (H stays H, V stays V).
 *  - Midpoint handle (hollow): drag a segment perpendicular to its
 *    axis; inserts two new corners so the segment shifts in parallel.
 *
 * Endpoints (path[0], path[n-1]) are not draggable — they're locked to
 * terminals / bus anchors. A vertex with no remaining degree of freedom
 * (both neighbors are endpoint-adjacent on perpendicular axes — i.e.
 * the corner of a pure L) gets no handle: use the midpoint to add bends.
 *
 * The drag source is `internal.wireRenders[id].path` (works for both
 * manual paths and auto-routed paths — first edit materializes the
 * auto-routed path into `Wire.path`).
 *
 * Port note: handles are tracked by the original's React keys (`v-${i}`,
 * `m-${s}`), so the DOM node holding pointer capture survives the re-renders
 * a drag causes. Native listeners run before the canvas host's tool
 * listeners and `stopPropagation()` keeps presses from reaching them;
 * SelectTool ignores `.ole-wire-handle` presses anyway.
 */

import { ChangeDetectionStrategy, Component, computed, effect } from '@angular/core';
import type { WireId } from '../../../core/model';
import { getViewportApi } from '../../../core/canvas/viewport-bus';
import { snap } from '../../../core/canvas/grid';
import { injectEditorStore, select } from '../../store/store-signal';

type Pt = [number, number];
type Axis = 'h' | 'v';

const EPS = 0.5;

function segAxis(a: Pt, b: Pt): Axis {
  return Math.abs(a[1] - b[1]) < EPS ? 'h' : 'v';
}

interface VertexVm {
  key: string;
  wireId: WireId;
  index: number;
  xLocked: boolean;
  yLocked: boolean;
  cx: number;
  cy: number;
  cursor: string;
}

interface MidVm {
  key: string;
  wireId: WireId;
  segIndex: number;
  axis: Axis;
  cx: number;
  cy: number;
  cursor: string;
}

interface VertexDrag {
  pointerId: number;
  startPath: Pt[];
  startSvg: Pt;
  index: number;
  xLocked: boolean;
  yLocked: boolean;
}

interface MidDrag {
  pointerId: number;
  startPath: Pt[];
  startSvg: Pt;
  axis: Axis;
  segIndex: number;
}

@Component({
  selector: 'g[sld-wire-handles]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (vm(); as v) {
      <svg:g class="ole-wire-handles" pointer-events="auto">
        @for (m of v.mids; track m.key) {
          <!-- Render at the true midpoint (no grid snap) so the handle sits
               exactly on top of the visible wire. -->
          <svg:g
            class="ole-wire-handle ole-wire-midpoint-group"
            [style.cursor]="m.cursor"
            (pointerdown)="onMidDown($event, m)"
            (pointermove)="onMidMove($event, m)"
            (pointerup)="finishMid($event, m)"
            (pointercancel)="finishMid($event, m)"
          >
            <!-- Invisible wider hit ring catches near-misses; the visible dot
                 is smaller for visual polish. -->
            <svg:circle class="ole-wire-midpoint-hit" [attr.cx]="m.cx" [attr.cy]="m.cy" r="8" />
            <svg:circle class="ole-wire-handle ole-wire-midpoint" [attr.cx]="m.cx" [attr.cy]="m.cy" r="3.5" />
          </svg:g>
        }
        @for (h of v.vertices; track h.key) {
          <svg:circle
            class="ole-wire-handle ole-wire-vertex"
            [attr.cx]="h.cx"
            [attr.cy]="h.cy"
            r="5"
            [style.cursor]="h.cursor"
            (pointerdown)="onVertexDown($event, h)"
            (pointermove)="onVertexMove($event, h)"
            (pointerup)="finishVertex($event, h)"
            (pointercancel)="finishVertex($event, h)"
            (dblclick)="onVertexDoubleClick($event, h)"
          />
        }
      </svg:g>
    }
  `,
})
export class SldWireHandles {
  private readonly store = injectEditorStore();
  private readonly selectedWire = select((s) => s.selectedWire);
  private readonly wireRenders = select((s) => s.internal.wireRenders);

  // Drag snapshots, one per handle (the original's per-handle `dragRef`).
  // They pin the bits pointermove needs. We deliberately do NOT re-read them
  // from the live view-model — the path mutates during the drag and a
  // re-render with shifted values would make subsequent moves contradict the
  // earlier moves (the H↔V oscillation the user reported). For midpoints,
  // after the first move splits the segment, the *live* `axis` flips H↔V on
  // the next render — re-reading it would oscillate between two shapes every
  // frame.
  private readonly vertexDrags = new Map<string, VertexDrag>();
  private readonly midDrags = new Map<string, MidDrag>();

  protected readonly vm = computed<{ mids: MidVm[]; vertices: VertexVm[] } | null>(() => {
    const selectedWire = this.selectedWire();
    if (!selectedWire) return null;
    const render = this.wireRenders().get(selectedWire);
    if (!render || render.path.length < 2) return null;

    const path = render.path as Pt[];
    const n = path.length;

    // Interior vertex handles — only when at least one axis is free.
    const vertices: VertexVm[] = [];
    for (let i = 1; i < n - 1; i++) {
      const prevAxis = segAxis(path[i - 1], path[i]);
      const nextAxis = segAxis(path[i], path[i + 1]);
      const prevEndpoint = i - 1 === 0;
      const nextEndpoint = i + 1 === n - 1;
      // A coordinate is locked when an endpoint-adjacent segment anchors it.
      // Horizontal segment to a fixed endpoint locks y; vertical locks x.
      const xLocked = (prevEndpoint && prevAxis === 'v') || (nextEndpoint && nextAxis === 'v');
      const yLocked = (prevEndpoint && prevAxis === 'h') || (nextEndpoint && nextAxis === 'h');
      if (xLocked && yLocked) continue;
      const cursor =
        xLocked && !yLocked ? 'ns-resize' : !xLocked && yLocked ? 'ew-resize' : 'move';
      vertices.push({
        key: `v-${i}`,
        wireId: selectedWire,
        index: i,
        xLocked,
        yLocked,
        cx: path[i][0],
        cy: path[i][1],
        cursor,
      });
    }

    // Segment midpoint handles — one per segment.
    const mids: MidVm[] = [];
    for (let s = 0; s < n - 1; s++) {
      const a = path[s];
      const b = path[s + 1];
      if (Math.abs(a[0] - b[0]) < EPS && Math.abs(a[1] - b[1]) < EPS) continue;
      const axis = segAxis(a, b);
      mids.push({
        key: `m-${s}`,
        wireId: selectedWire,
        segIndex: s,
        axis,
        cx: (a[0] + b[0]) / 2,
        cy: (a[1] + b[1]) / 2,
        cursor: axis === 'h' ? 'ns-resize' : 'ew-resize',
      });
    }

    return { mids, vertices };
  });

  constructor() {
    // A handle that leaves the DOM takes its drag snapshot with it (React
    // unmount semantics) — otherwise a later handle with the same key would
    // resume a stale gesture.
    effect(() => {
      const v = this.vm();
      const live = new Set<string>([
        ...(v?.mids.map((m) => m.key) ?? []),
        ...(v?.vertices.map((h) => h.key) ?? []),
      ]);
      for (const k of [...this.vertexDrags.keys()]) if (!live.has(k)) this.vertexDrags.delete(k);
      for (const k of [...this.midDrags.keys()]) if (!live.has(k)) this.midDrags.delete(k);
    });
  }

  // -------------------------------------------------------------------------
  // Vertex handle
  // -------------------------------------------------------------------------

  protected onVertexDown(e: PointerEvent, h: VertexVm): void {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    const viewport = getViewportApi();
    if (!viewport) return;
    const cur = this.store.getState().internal.wireRenders.get(h.wireId);
    if (!cur) return;
    this.vertexDrags.set(h.key, {
      pointerId: e.pointerId,
      startPath: cur.path.map((p) => [p[0], p[1]] as Pt),
      startSvg: viewport.screenToSvg(e.clientX, e.clientY),
      index: h.index,
      xLocked: h.xLocked,
      yLocked: h.yLocked,
    });
    document.body.style.cursor = h.cursor;
    (e.target as SVGCircleElement).setPointerCapture(e.pointerId);
  }

  protected onVertexMove(e: PointerEvent, h: VertexVm): void {
    const drag = this.vertexDrags.get(h.key);
    const viewport = getViewportApi();
    if (!drag || e.pointerId !== drag.pointerId || !viewport) return;
    const cur = viewport.screenToSvg(e.clientX, e.clientY);
    const sp = drag.startPath;
    const idx = drag.index;
    if (idx <= 0 || idx >= sp.length - 1) return;
    const orig = sp[idx];
    const newPos: Pt = [
      drag.xLocked ? orig[0] : snap(orig[0] + (cur[0] - drag.startSvg[0])),
      drag.yLocked ? orig[1] : snap(orig[1] + (cur[1] - drag.startSvg[1])),
    ];
    if (newPos[0] === orig[0] && newPos[1] === orig[1]) return;

    const next = sp.map((p) => [p[0], p[1]] as Pt);
    next[idx] = newPos;
    const prevAxis = segAxis(sp[idx - 1], sp[idx]);
    if (idx - 1 > 0) {
      if (prevAxis === 'h') next[idx - 1] = [sp[idx - 1][0], newPos[1]];
      else next[idx - 1] = [newPos[0], sp[idx - 1][1]];
    }
    const nextAxis = segAxis(sp[idx], sp[idx + 1]);
    if (idx + 1 < sp.length - 1) {
      if (nextAxis === 'h') next[idx + 1] = [sp[idx + 1][0], newPos[1]];
      else next[idx + 1] = [newPos[0], sp[idx + 1][1]];
    }
    this.store.getState().updateWirePath(h.wireId, next);
  }

  protected finishVertex(e: PointerEvent, h: VertexVm): void {
    const drag = this.vertexDrags.get(h.key);
    if (!drag || e.pointerId !== drag.pointerId) return;
    const el = e.target as SVGCircleElement;
    if (el.hasPointerCapture(e.pointerId)) {
      el.releasePointerCapture(e.pointerId);
    }
    this.vertexDrags.delete(h.key);
    document.body.style.cursor = '';
  }

  protected onVertexDoubleClick(e: MouseEvent, h: VertexVm): void {
    e.stopPropagation();
    e.preventDefault();
    const cur = this.store.getState().internal.wireRenders.get(h.wireId);
    if (!cur || cur.path.length <= 2) return;
    const index = h.index;
    if (index <= 0 || index >= cur.path.length - 1) return;
    const removed = cur.path.filter((_, i) => i !== index);
    this.store.getState().updateWirePath(h.wireId, removed);
  }

  // -------------------------------------------------------------------------
  // Midpoint handle
  // -------------------------------------------------------------------------

  protected onMidDown(e: PointerEvent, m: MidVm): void {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    const viewport = getViewportApi();
    if (!viewport) return;
    const cur = this.store.getState().internal.wireRenders.get(m.wireId);
    if (!cur) return;
    this.midDrags.set(m.key, {
      pointerId: e.pointerId,
      startPath: cur.path.map((p) => [p[0], p[1]] as Pt),
      startSvg: viewport.screenToSvg(e.clientX, e.clientY),
      axis: m.axis,
      segIndex: m.segIndex,
    });
    document.body.style.cursor = m.cursor;
    (e.currentTarget as SVGElement).setPointerCapture(e.pointerId);
  }

  protected onMidMove(e: PointerEvent, m: MidVm): void {
    const drag = this.midDrags.get(m.key);
    const viewport = getViewportApi();
    if (!drag || e.pointerId !== drag.pointerId || !viewport) return;
    const cur = viewport.screenToSvg(e.clientX, e.clientY);
    const sp = drag.startPath;
    const seg = drag.segIndex;
    if (seg >= sp.length - 1) return;
    const segA = sp[seg];
    const segB = sp[seg + 1];
    const built: Pt[] = [];
    for (let i = 0; i <= seg; i++) built.push(sp[i]);
    if (drag.axis === 'h') {
      const newY = snap(segA[1] + (cur[1] - drag.startSvg[1]));
      built.push([segA[0], newY]);
      built.push([segB[0], newY]);
    } else {
      const newX = snap(segA[0] + (cur[0] - drag.startSvg[0]));
      built.push([newX, segA[1]]);
      built.push([newX, segB[1]]);
    }
    for (let i = seg + 1; i < sp.length; i++) built.push(sp[i]);
    this.store.getState().updateWirePath(m.wireId, built);
  }

  protected finishMid(e: PointerEvent, m: MidVm): void {
    const drag = this.midDrags.get(m.key);
    if (!drag || e.pointerId !== drag.pointerId) return;
    const t = e.currentTarget as SVGElement;
    if (t.hasPointerCapture(e.pointerId)) t.releasePointerCapture(e.pointerId);
    this.midDrags.delete(m.key);
    document.body.style.cursor = '';
  }
}
