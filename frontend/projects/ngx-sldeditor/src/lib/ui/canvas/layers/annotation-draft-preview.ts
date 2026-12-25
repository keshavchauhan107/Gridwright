/**
 * Port of the React original's `canvas/AnnotationDraftPreview.tsx`.
 *
 * Live ghost for the annotation drawing tools (rect / ellipse / line / table). Reads
 * `annotationDraft` from the store and renders exactly the geometry the tool
 * would commit — both sides call the same `draft*` helpers in
 * `lib/annotation-geom`, so the preview can never lie about the result.
 *
 * The table preview adds a "cols × rows" count badge near the cursor,
 * mirroring word-processor table insertion.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { select } from '../../store/store-signal';
import {
  ANNOTATION_DASH,
  draftLineEnd,
  draftRect,
  draftTable,
  TABLE_DEFAULT_CELL_H,
  TABLE_DEFAULT_CELL_W,
} from '../../../core/lib/annotation-geom';

interface Seg {
  key: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

interface RectVm {
  kind: 'rect';
  x: number;
  y: number;
  w: number;
  h: number;
}
interface EllipseVm {
  kind: 'ellipse';
  cx: number;
  cy: number;
  rx: number;
  ry: number;
}
interface LineVm {
  kind: 'line';
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}
interface TableVm {
  kind: 'table';
  x: number;
  y: number;
  w: number;
  h: number;
  lines: Seg[];
  bx: number;
  by: number;
  cols: number;
  rows: number;
}
type DraftVm = RectVm | EllipseVm | LineVm | TableVm;

@Component({
  selector: 'g[sld-annotation-draft-preview]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (vm(); as v) {
      <svg:g class="ole-ann-draft" pointer-events="none">
        @if (asRect(v); as r) {
          <svg:rect
            [attr.x]="r.x"
            [attr.y]="r.y"
            [attr.width]="r.w"
            [attr.height]="r.h"
            [attr.stroke-dasharray]="dash"
          />
        }
        @if (asEllipse(v); as e) {
          <svg:ellipse [attr.cx]="e.cx" [attr.cy]="e.cy" [attr.rx]="e.rx" [attr.ry]="e.ry" />
        }
        @if (asLine(v); as l) {
          <svg:line [attr.x1]="l.x1" [attr.y1]="l.y1" [attr.x2]="l.x2" [attr.y2]="l.y2" />
        }
        @if (asTable(v); as t) {
          <svg:rect [attr.x]="t.x" [attr.y]="t.y" [attr.width]="t.w" [attr.height]="t.h" />
          @for (s of t.lines; track s.key) {
            <svg:line [attr.x1]="s.x1" [attr.y1]="s.y1" [attr.x2]="s.x2" [attr.y2]="s.y2" />
          }
          <svg:text class="ole-ann-draft-badge" [attr.x]="t.bx" [attr.y]="t.by">{{ t.cols }} × {{ t.rows }}</svg:text>
        }
      </svg:g>
    }
  `,
})
export class SldAnnotationDraftPreview {
  private readonly draft = select((s) => s.annotationDraft);
  protected readonly dash = ANNOTATION_DASH;

  protected readonly vm = computed<DraftVm | null>(() => {
    const draft = this.draft();
    if (!draft) return null;

    if (draft.kind === 'rect') {
      const { at, size } = draftRect(draft);
      return { kind: 'rect', x: at[0], y: at[1], w: size[0], h: size[1] };
    }

    if (draft.kind === 'ellipse') {
      // Same swept box as a rect (`draftRect` handles the Shift constraint), so
      // the circle-vs-square gesture is identical in both tools.
      const { at, size } = draftRect(draft);
      return {
        kind: 'ellipse',
        cx: at[0] + size[0] / 2,
        cy: at[1] + size[1] / 2,
        rx: size[0] / 2,
        ry: size[1] / 2,
      };
    }

    if (draft.kind === 'line') {
      const end = draftLineEnd(draft);
      return { kind: 'line', x1: draft.start[0], y1: draft.start[1], x2: end[0], y2: end[1] };
    }

    // Table: uniform default-size cells; the count follows the swept area.
    const { at, cols, rows } = draftTable(draft);
    const w = cols * TABLE_DEFAULT_CELL_W;
    const h = rows * TABLE_DEFAULT_CELL_H;
    const lines: Seg[] = [];
    for (let c = 1; c < cols; c++) {
      const x = at[0] + c * TABLE_DEFAULT_CELL_W;
      lines.push({ key: `c${c}`, x1: x, y1: at[1], x2: x, y2: at[1] + h });
    }
    for (let r = 1; r < rows; r++) {
      const y = at[1] + r * TABLE_DEFAULT_CELL_H;
      lines.push({ key: `r${r}`, x1: at[0], y1: y, x2: at[0] + w, y2: y });
    }
    return {
      kind: 'table',
      x: at[0],
      y: at[1],
      w,
      h,
      lines,
      bx: draft.current[0] + 12,
      by: draft.current[1] - 8,
      cols,
      rows,
    };
  });

  // Narrowing helpers for the template.
  protected asRect(v: DraftVm): RectVm | null {
    return v.kind === 'rect' ? v : null;
  }
  protected asEllipse(v: DraftVm): EllipseVm | null {
    return v.kind === 'ellipse' ? v : null;
  }
  protected asLine(v: DraftVm): LineVm | null {
    return v.kind === 'line' ? v : null;
  }
  protected asTable(v: DraftVm): TableVm | null {
    return v.kind === 'table' ? v : null;
  }
}
