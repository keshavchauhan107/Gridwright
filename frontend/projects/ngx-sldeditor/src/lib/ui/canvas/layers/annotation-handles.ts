/**
 * Port of the React original's `canvas/AnnotationHandles.tsx`.
 *
 * Edit handles for the selected annotation:
 *   - rect / ellipse / table: 8 resize grips (corners + edge midpoints);
 *   - table: extra invisible strips over internal column/row borders that
 *     drag individual column widths / row heights (Excel-style);
 *   - line: one grip per vertex (shift = 45° constraint against its
 *     neighbor);
 *   - text: none (font size lives in the property panel).
 *
 * Handles capture their own pointer events (SelectTool ignores
 * `.ole-annotation-handle` targets). During a drag the new geometry is
 * published as `annotationPreview` — a store-ephemeral override the
 * annotation layer renders instead of the model — and committed as a single
 * `updateAnnotation` on release, so one drag = one undo entry.
 *
 * Port note: the original's per-grip components (`RectGrip`, `TableGrip`,
 * `ColStrip`, `RowStrip`, `VertexGrip`) each owned a `useGripDrag` instance.
 * Here every grip is a view-model entry carrying a `GripSpec`; `onDelta` /
 * `commitFields` switch on it, with exactly the original maths. Grips are
 * tracked by the original's React keys so the node holding pointer capture
 * survives the preview re-renders.
 */

import { ChangeDetectionStrategy, Component, computed, effect } from '@angular/core';
import { soleSelectedAnnotation } from '../../../core/store';
import {
  annotationKind,
  type Annotation,
  type BoxAnnotation,
  type LineAnnotation,
  type TableAnnotation,
} from '../../../core/model';
import {
  constrain45,
  lineAbsPoints,
  MIN_RECT_SIZE,
  TABLE_MIN_COL_W,
  TABLE_MIN_ROW_H,
  tableColEdges,
  tableRowEdges,
  tableSize,
} from '../../../core/lib/annotation-geom';
import { getViewportApi } from '../../../core/canvas/viewport-bus';
import { snap } from '../../../core/canvas/grid';
import { injectEditorStore, select } from '../../store/store-signal';

const HANDLE_SIZE = 7;
const STRIP_HALF = 3;

type Dir = -1 | 0 | 1;

/** What a grip does when dragged (one per original grip component). */
type GripSpec =
  | { type: 'box'; dirX: Dir; dirY: Dir }
  | { type: 'table'; dirX: Dir; dirY: Dir }
  /** Index of the column to the *left* of this border. */
  | { type: 'col'; index: number }
  /** Index of the row *above* this border. */
  | { type: 'row'; index: number }
  | { type: 'vertex'; index: number };

interface GripVm {
  key: string;
  spec: GripSpec;
  circle: boolean;
  cls: string;
  cursor: string;
  // rect grips
  x: number;
  y: number;
  w: number;
  h: number;
  // circle grips
  cx: number;
  cy: number;
  r: number;
}

interface DragCtx {
  pointerId: number;
  startSvg: [number, number];
  orig: Annotation;
  spec: GripSpec;
}

/** Resize a bounding box from one of 8 grips, clamped to a minimum size. */
function resizeBox(
  at: [number, number],
  size: [number, number],
  dirX: Dir,
  dirY: Dir,
  dx: number,
  dy: number,
  minW: number,
  minH: number,
): { at: [number, number]; size: [number, number] } {
  let [x, y] = at;
  let [w, h] = size;
  if (dirX === 1) w = Math.max(minW, size[0] + dx);
  if (dirX === -1) {
    w = Math.max(minW, size[0] - dx);
    x = at[0] + size[0] - w;
  }
  if (dirY === 1) h = Math.max(minH, size[1] + dy);
  if (dirY === -1) {
    h = Math.max(minH, size[1] - dy);
    y = at[1] + size[1] - h;
  }
  return { at: [x, y], size: [w, h] };
}

const GRIPS: { dirX: Dir; dirY: Dir; cursor: string }[] = [
  { dirX: -1, dirY: -1, cursor: 'nwse-resize' },
  { dirX: 0, dirY: -1, cursor: 'ns-resize' },
  { dirX: 1, dirY: -1, cursor: 'nesw-resize' },
  { dirX: 1, dirY: 0, cursor: 'ew-resize' },
  { dirX: 1, dirY: 1, cursor: 'nwse-resize' },
  { dirX: 0, dirY: 1, cursor: 'ns-resize' },
  { dirX: -1, dirY: 1, cursor: 'nesw-resize' },
  { dirX: -1, dirY: 0, cursor: 'ew-resize' },
];

function gripPos(
  at: [number, number],
  size: [number, number],
  dirX: Dir,
  dirY: Dir,
): [number, number] {
  const x = dirX === -1 ? at[0] : dirX === 1 ? at[0] + size[0] : at[0] + size[0] / 2;
  const y = dirY === -1 ? at[1] : dirY === 1 ? at[1] + size[1] : at[1] + size[1] / 2;
  return [x, y];
}

function scaleTracks(tracks: number[], ratio: number, min: number): number[] {
  return tracks.map((t) => Math.max(min, Math.round(t * ratio)));
}

/** The square `Grip` of the original. */
function squareGrip(key: string, spec: GripSpec, pos: [number, number], cursor: string): GripVm {
  return {
    key,
    spec,
    circle: false,
    cls: 'ole-annotation-handle',
    cursor,
    x: pos[0] - HANDLE_SIZE / 2,
    y: pos[1] - HANDLE_SIZE / 2,
    w: HANDLE_SIZE,
    h: HANDLE_SIZE,
    cx: 0,
    cy: 0,
    r: 0,
  };
}

/** Maps the drag vector to a preview annotation (the original's `onDelta`s). */
function onDelta(spec: GripSpec, orig: Annotation, dx: number, dy: number, e: PointerEvent): Annotation {
  switch (spec.type) {
    case 'box': {
      const o = orig as BoxAnnotation;
      const r = resizeBox(o.at, o.size, spec.dirX, spec.dirY, dx, dy, MIN_RECT_SIZE, MIN_RECT_SIZE);
      return { ...o, at: r.at, size: r.size };
    }
    case 'table': {
      const o = orig as TableAnnotation;
      const origSize = tableSize(o);
      const r = resizeBox(
        o.at,
        origSize,
        spec.dirX,
        spec.dirY,
        dx,
        dy,
        TABLE_MIN_COL_W * o.colWidths.length,
        TABLE_MIN_ROW_H * o.rowHeights.length,
      );
      // Proportional scale, then clamp every track to its minimum. The
      // anchored edge is recomputed from the actual post-clamp totals so the
      // opposite edge stays visually fixed.
      const colWidths = scaleTracks(o.colWidths, r.size[0] / origSize[0], TABLE_MIN_COL_W);
      const rowHeights = scaleTracks(o.rowHeights, r.size[1] / origSize[1], TABLE_MIN_ROW_H);
      const w = colWidths.reduce((a, b) => a + b, 0);
      const h = rowHeights.reduce((a, b) => a + b, 0);
      const at: [number, number] = [
        spec.dirX === -1 ? o.at[0] + origSize[0] - w : o.at[0],
        spec.dirY === -1 ? o.at[1] + origSize[1] - h : o.at[1],
      ];
      return { ...o, at, colWidths, rowHeights };
    }
    case 'col': {
      const o = orig as TableAnnotation;
      const colWidths = [...o.colWidths];
      colWidths[spec.index] = Math.max(TABLE_MIN_COL_W, o.colWidths[spec.index] + dx);
      return { ...o, colWidths };
    }
    case 'row': {
      const o = orig as TableAnnotation;
      const rowHeights = [...o.rowHeights];
      rowHeights[spec.index] = Math.max(TABLE_MIN_ROW_H, o.rowHeights[spec.index] + dy);
      return { ...o, rowHeights };
    }
    case 'vertex': {
      const o = orig as LineAnnotation;
      const index = spec.index;
      const points = o.points.map((p) => [...p] as [number, number]);
      let np: [number, number] = [o.points[index][0] + dx, o.points[index][1] + dy];
      if (e.shiftKey) {
        // Constrain against the adjacent vertex so leaders snap to 45°s.
        const anchor = o.points[index - 1] ?? o.points[index + 1] ?? ([0, 0] as [number, number]);
        np = constrain45(anchor, np);
      }
      points[index] = np;
      return { ...o, points };
    }
  }
}

/** The fields one drag commits to the model (the original's `commitFields`s). */
function commitFields(spec: GripSpec, final: Annotation): Record<string, unknown> {
  switch (spec.type) {
    case 'box': {
      const f = final as BoxAnnotation;
      return { at: f.at, size: f.size };
    }
    case 'table': {
      const f = final as TableAnnotation;
      return { at: f.at, colWidths: f.colWidths, rowHeights: f.rowHeights };
    }
    case 'col':
      return { colWidths: (final as TableAnnotation).colWidths };
    case 'row':
      return { rowHeights: (final as TableAnnotation).rowHeights };
    case 'vertex':
      return { points: (final as LineAnnotation).points };
  }
}

@Component({
  selector: 'g[sld-annotation-handles]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (vm(); as v) {
      <svg:g class="ole-annotation-handles" pointer-events="auto">
        @for (g of v.grips; track g.key) {
          @if (g.circle) {
            <svg:circle
              [attr.class]="g.cls"
              [attr.cx]="g.cx"
              [attr.cy]="g.cy"
              [attr.r]="g.r"
              [style.cursor]="g.cursor"
              (pointerdown)="onPointerDown($event, g, v.model)"
              (pointermove)="onPointerMove($event, g)"
              (pointerup)="onPointerUp($event, g, v.model)"
              (pointercancel)="onPointerCancel($event, g)"
            />
          } @else {
            <svg:rect
              [attr.class]="g.cls"
              [attr.x]="g.x"
              [attr.y]="g.y"
              [attr.width]="g.w"
              [attr.height]="g.h"
              [style.cursor]="g.cursor"
              (pointerdown)="onPointerDown($event, g, v.model)"
              (pointermove)="onPointerMove($event, g)"
              (pointerup)="onPointerUp($event, g, v.model)"
              (pointercancel)="onPointerCancel($event, g)"
            />
          }
        }
      </svg:g>
    }
  `,
})
export class SldAnnotationHandles {
  private readonly store = injectEditorStore();
  // Resize/vertex grips are single-target: a multi- or mixed selection shows
  // none (dragging one member's grip would resize just that member).
  private readonly selectedId = select(soleSelectedAnnotation);
  private readonly annotations = select((s) => s.diagram.annotations);
  private readonly preview = select((s) => s.annotationPreview);
  private readonly readOnly = select((s) => s.readOnly);
  /** Per-grip drag state (the original's per-grip `useGripDrag` ref). */
  private readonly drags = new Map<string, DragCtx>();

  protected readonly vm = computed<{ model: Annotation; grips: GripVm[] } | null>(() => {
    const selectedId = this.selectedId();
    if (this.readOnly() || !selectedId) return null;
    const model = (this.annotations() ?? []).find((a) => a.id === selectedId);
    if (!model) return null;
    const preview = this.preview();
    const ann = preview?.id === selectedId ? preview : model;

    const grips: GripVm[] = [];
    switch (annotationKind(ann)) {
      // Rect and ellipse are both anchored by `at` + `size`, so one set of box
      // grips drives both — no ellipse-specific resize maths.
      case 'rect':
      case 'ellipse': {
        const box = ann as BoxAnnotation;
        GRIPS.forEach((g, i) =>
          grips.push(
            squareGrip(
              `box-${i}`,
              { type: 'box', dirX: g.dirX, dirY: g.dirY },
              gripPos(box.at, box.size, g.dirX, g.dirY),
              g.cursor,
            ),
          ),
        );
        break;
      }
      // Table — 8 outer grips (proportional scale) + per-border strips.
      case 'table': {
        const t = ann as TableAnnotation;
        const size = tableSize(t);
        const colE = tableColEdges(t);
        const rowE = tableRowEdges(t);
        colE.slice(1, -1).forEach((cx, i) =>
          grips.push({
            key: `table-c${i}`,
            spec: { type: 'col', index: i },
            circle: false,
            cls: 'ole-annotation-handle ole-annotation-handle-strip',
            cursor: 'col-resize',
            x: t.at[0] + cx - STRIP_HALF,
            y: t.at[1],
            w: STRIP_HALF * 2,
            h: size[1],
            cx: 0,
            cy: 0,
            r: 0,
          }),
        );
        rowE.slice(1, -1).forEach((ry, i) =>
          grips.push({
            key: `table-r${i}`,
            spec: { type: 'row', index: i },
            circle: false,
            cls: 'ole-annotation-handle ole-annotation-handle-strip',
            cursor: 'row-resize',
            x: t.at[0],
            y: t.at[1] + ry - STRIP_HALF,
            w: size[0],
            h: STRIP_HALF * 2,
            cx: 0,
            cy: 0,
            r: 0,
          }),
        );
        GRIPS.forEach((g, i) =>
          grips.push(
            squareGrip(
              `table-${i}`,
              { type: 'table', dirX: g.dirX, dirY: g.dirY },
              gripPos(t.at, size, g.dirX, g.dirY),
              g.cursor,
            ),
          ),
        );
        break;
      }
      // Line — one grip per vertex.
      case 'line': {
        lineAbsPoints(ann as LineAnnotation).forEach((p, i) =>
          grips.push({
            key: `line-${i}`,
            spec: { type: 'vertex', index: i },
            circle: true,
            cls: 'ole-annotation-handle',
            cursor: 'move',
            x: 0,
            y: 0,
            w: 0,
            h: 0,
            cx: p[0],
            cy: p[1],
            r: 4.5,
          }),
        );
        break;
      }
      default:
        return null;
    }
    return { model, grips };
  });

  constructor() {
    // A grip that leaves the DOM takes its drag state with it (React unmount
    // semantics) — otherwise a later grip with the same key would resume a
    // stale gesture.
    effect(() => {
      const v = this.vm();
      const live = new Set(v?.grips.map((g) => g.key) ?? []);
      for (const k of [...this.drags.keys()]) if (!live.has(k)) this.drags.delete(k);
    });
  }

  // -------------------------------------------------------------------------
  // Shared drag plumbing (the original's `useGripDrag`)
  // -------------------------------------------------------------------------

  protected onPointerDown(e: PointerEvent, g: GripVm, model: Annotation): void {
    if (e.button !== 0) return;
    e.stopPropagation();
    e.preventDefault();
    const viewport = getViewportApi();
    if (!viewport) return;
    this.drags.set(g.key, {
      pointerId: e.pointerId,
      startSvg: viewport.screenToSvg(e.clientX, e.clientY),
      orig: structuredClone(model),
      spec: g.spec,
    });
    (e.target as SVGElement).setPointerCapture(e.pointerId);
  }

  protected onPointerMove(e: PointerEvent, g: GripVm): void {
    const drag = this.drags.get(g.key);
    const viewport = getViewportApi();
    if (!drag || e.pointerId !== drag.pointerId || !viewport) return;
    const cur = viewport.screenToSvg(e.clientX, e.clientY);
    const dx = snap(cur[0] - drag.startSvg[0]);
    const dy = snap(cur[1] - drag.startSvg[1]);
    this.store.getState().setAnnotationPreview(onDelta(drag.spec, drag.orig, dx, dy, e));
  }

  protected onPointerUp(e: PointerEvent, g: GripVm, model: Annotation): void {
    const drag = this.drags.get(g.key);
    if (!drag || e.pointerId !== drag.pointerId) return;
    this.drags.delete(g.key);
    const el = e.target as SVGElement;
    if (el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId);
    const store = this.store.getState();
    const finalPreview = store.annotationPreview;
    store.setAnnotationPreview(null);
    if (finalPreview && finalPreview.id === model.id) {
      store.updateAnnotation(model.id, commitFields(drag.spec, finalPreview));
    }
  }

  protected onPointerCancel(e: PointerEvent, g: GripVm): void {
    const drag = this.drags.get(g.key);
    if (!drag || e.pointerId !== drag.pointerId) return;
    this.drags.delete(g.key);
    this.store.getState().setAnnotationPreview(null);
  }
}
