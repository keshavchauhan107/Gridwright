/**
 * Port of the React original's `canvas/FreeAnnotationLayer.tsx`.
 *
 * Renders user-created free annotations from `diagram.annotations` — text
 * notes, rect group-frames, lines and tables. All variants share the
 * conventions established by text notes:
 *
 *   - the wrapping group carries `data-annotation-id` for DOM hit-testing;
 *   - `data-selected` drives the CSS selection recolor;
 *   - moving is handled generically by SelectTool (drag → patch `at`).
 *
 * Hit semantics differ deliberately per shape:
 *   - text: a padded invisible rect over the block (small, harmless);
 *   - rect: **border only** — the interior stays click-transparent so a
 *     group frame never blocks selecting the devices inside it;
 *   - line: a fat invisible stroke band along the polyline;
 *   - table: the whole surface (tables are opaque objects, not overlays).
 *
 * While a resize/vertex handle drag is in flight, `annotationPreview`
 * overrides the model annotation with the same id so the shape tracks the
 * pointer without touching the undo history.
 *
 * Port notes:
 *   - The in-canvas editors keep the original's DOM (`foreignObject.ole-free-
 *     annotation-edit-fo > div[contenteditable]`, `foreignObject.ole-ann-cell-
 *     edit-fo > input`) because `exitDrawingState()` blurs them by selector to
 *     commit. Their initial content is written once (uncontrolled, like
 *     React's text child / `defaultValue`) by `CanvasEditorInitDirective`.
 *   - The cell `<input>` is re-created per cell (the original's
 *     `key={`${row}-${col}`}`), and its handlers close over that cell's
 *     view-model, as the React closures did.
 *   - The editors' `stopPropagation()` on pointerdown/mousedown runs on a
 *     native listener, i.e. before the canvas host's tool listeners (React's
 *     delegated handler ran after them), so a press inside an editor now
 *     really never reaches the active tool — what the original comment
 *     intends.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { injectEditorStore, select } from '../../store/store-signal';
import {
  annotationKind,
  type Annotation,
  type BoxAnnotation,
  type EllipseAnnotation,
  type LineAnnotation,
  type RectAnnotation,
  type TableAnnotation,
  type TextAnnotation,
} from '../../../core/model';
import {
  ANNOTATION_FONT_SIZE,
  ellipseGeom,
  lineAbsPoints,
  lineArrowHeads,
  RECT_LABEL_PAD,
  strokeDash,
  strokeW,
  TABLE_CELL_PAD_X,
  tableColEdges,
  tableRowEdges,
  tableSize,
} from '../../../core/lib/annotation-geom';
import { inkClass } from '../../../core/lib/colors';
import { CanvasEditorInitDirective } from './canvas-editor-init.directive';

const DEFAULT_FONT_SIZE = ANNOTATION_FONT_SIZE;
const LINE_HEIGHT = 1.25;
// foreignObject must be sized in canvas units; pick a generous box so the
// editor can grow without clipping.
const EDIT_W = 320;
const EDIT_H = 200;

interface LabelVm {
  x: number;
  y: number;
  text: string;
}

interface BaseVm {
  id: string;
  cls: string;
  selected: 'true' | null;
}

interface RectVm extends BaseVm {
  view: 'rect';
  fill: boolean;
  x: number;
  y: number;
  w: number;
  h: number;
  dash: string | null;
  sw: number;
  label: LabelVm | null;
}

interface EllipseVm extends BaseVm {
  view: 'ellipse';
  fill: boolean;
  cx: number;
  cy: number;
  rx: number;
  ry: number;
  dash: string | null;
  sw: number;
  label: LabelVm | null;
}

interface LineVm extends BaseVm {
  view: 'line';
  points: string;
  dash: string | null;
  sw: number;
  arrows: string[];
}

interface CellClipVm {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

interface CellTextVm {
  key: string;
  x: number;
  y: number;
  clip: string | null;
  text: string;
}

interface CellEditorVm {
  key: string;
  ann: TableAnnotation;
  row: number;
  col: number;
  value: string;
  x: number;
  y: number;
  w: number;
  h: number;
  font: string;
}

interface TableVm extends BaseVm {
  view: 'table';
  x: number;
  y: number;
  w: number;
  h: number;
  fs: number;
  grid: string;
  clips: CellClipVm[];
  texts: CellTextVm[];
  /** 0 or 1 entries — a list so the `<input>` is re-created per cell. */
  editor: CellEditorVm[];
}

interface TextLineVm {
  key: number;
  x: number;
  y: number;
  text: string;
}

interface TextVm extends BaseVm {
  view: 'text';
  hx: number;
  hy: number;
  hw: number;
  hh: number;
  fs: number;
  lines: TextLineVm[];
}

interface EditingVm extends BaseVm {
  view: 'editing';
  ann: TextAnnotation;
  x: number;
  y: number;
  fs: number;
}

type AnnVm = RectVm | EllipseVm | LineVm | TableVm | TextVm | EditingVm;

/** Join class names, dropping the undefined an absent ink colour produces. */
function cx(...parts: (string | undefined)[]): string {
  return parts.filter(Boolean).join(' ');
}

/** Caption inside the top-left of a box shape's bounding box. */
function boxLabel(ann: BoxAnnotation): LabelVm | null {
  if (!ann.label) return null;
  return {
    x: ann.at[0] + RECT_LABEL_PAD,
    y: ann.at[1] + RECT_LABEL_PAD + DEFAULT_FONT_SIZE * 0.85,
    text: ann.label,
  };
}

function rectVm(ann: RectAnnotation, selected: 'true' | null): RectVm {
  const [x, y] = ann.at;
  const [w, h] = ann.size;
  return {
    view: 'rect',
    id: ann.id,
    cls: cx('ole-ann ole-ann-rect', inkClass(ann.color)),
    selected,
    fill: ann.fill === 'tint',
    x,
    y,
    w,
    h,
    dash: strokeDash(ann.stroke ?? 'dashed') ?? null,
    sw: strokeW(ann.strokeWidth),
    label: boxLabel(ann),
  };
}

function ellipseVm(ann: EllipseAnnotation, selected: 'true' | null): EllipseVm {
  const g = ellipseGeom(ann);
  return {
    view: 'ellipse',
    id: ann.id,
    cls: cx('ole-ann ole-ann-ellipse', inkClass(ann.color)),
    selected,
    fill: ann.fill === 'tint',
    cx: g.cx,
    cy: g.cy,
    rx: g.rx,
    ry: g.ry,
    dash: strokeDash(ann.stroke) ?? null,
    sw: strokeW(ann.strokeWidth),
    label: boxLabel(ann),
  };
}

function lineVm(ann: LineAnnotation, selected: 'true' | null): LineVm {
  const pts = lineAbsPoints(ann);
  return {
    view: 'line',
    id: ann.id,
    cls: cx('ole-ann ole-ann-line-group', inkClass(ann.color)),
    selected,
    points: pts.map((p) => `${p[0]},${p[1]}`).join(' '),
    dash: strokeDash(ann.stroke) ?? null,
    sw: strokeW(ann.strokeWidth),
    arrows: lineArrowHeads(pts, ann.arrow).map((tri) => tri.map((p) => `${p[0]},${p[1]}`).join(' ')),
  };
}

function tableVm(
  ann: TableAnnotation,
  selected: 'true' | null,
  editingCell: [number, number] | null,
): TableVm {
  const [x, y] = ann.at;
  const [w, h] = tableSize(ann);
  const colE = tableColEdges(ann);
  const rowE = tableRowEdges(ann);
  const fs = ann.fontSize ?? DEFAULT_FONT_SIZE;

  // Internal grid lines as one path (cheap even for large tables).
  let grid = '';
  for (let c = 1; c < ann.colWidths.length; c++) {
    grid += `M${x + colE[c]} ${y}V${y + h}`;
  }
  for (let r = 1; r < ann.rowHeights.length; r++) {
    grid += `M${x} ${y + rowE[r]}H${x + w}`;
  }

  const texts: CellTextVm[] = [];
  const clips: CellClipVm[] = [];
  for (let r = 0; r < ann.rowHeights.length; r++) {
    for (let c = 0; c < ann.colWidths.length; c++) {
      const value = ann.cells[r]?.[c] ?? '';
      if (value === '') continue;
      const cw = ann.colWidths[c];
      const tx = x + colE[c] + TABLE_CELL_PAD_X;
      const ty = y + rowE[r] + ann.rowHeights[r] / 2 + fs * 0.35;
      // Clip only when the text likely overflows its cell — keeps the DOM
      // lean for the common short-label case.
      const needsClip = value.length * fs * 0.55 > cw - 2 * TABLE_CELL_PAD_X;
      const clipId = `ole-ann-clip-${ann.id}-${r}-${c}`;
      if (needsClip) {
        clips.push({ id: clipId, x: x + colE[c], y: y + rowE[r], w: cw, h: ann.rowHeights[r] });
      }
      texts.push({
        key: `${r}-${c}`,
        x: tx,
        y: ty,
        clip: needsClip ? `url(#${clipId})` : null,
        text: value,
      });
    }
  }

  const editor: CellEditorVm[] = [];
  if (editingCell) {
    const [row, col] = editingCell;
    editor.push({
      key: `${row}-${col}`,
      ann,
      row,
      col,
      value: ann.cells[row]?.[col] ?? '',
      x: ann.at[0] + colE[col],
      y: ann.at[1] + rowE[row],
      w: ann.colWidths[col],
      h: ann.rowHeights[row],
      font: `${fs}px ui-sans-serif, system-ui, sans-serif`,
    });
  }

  return {
    view: 'table',
    id: ann.id,
    cls: cx('ole-ann ole-ann-table', inkClass(ann.color)),
    selected,
    x,
    y,
    w,
    h,
    fs,
    grid,
    clips,
    texts,
    editor,
  };
}

function textVm(ann: TextAnnotation, selected: 'true' | null): TextVm {
  const fs = ann.fontSize ?? DEFAULT_FONT_SIZE;
  const lines = ann.text === '' ? [''] : ann.text.split('\n');
  // Reasonable bbox estimate purely for the selection halo. Width is heuristic
  // (avg ~0.55 em per char); the actual click hit is on the text glyphs.
  const widthGuess = Math.max(20, ...lines.map((l) => l.length * fs * 0.55));
  const heightGuess = lines.length * fs * LINE_HEIGHT;
  return {
    view: 'text',
    id: ann.id,
    cls: cx('ole-free-annotation', inkClass(ann.color)),
    selected,
    hx: ann.at[0] - 1,
    hy: ann.at[1] - 1,
    hw: widthGuess + 2,
    hh: heightGuess + 2,
    fs,
    lines: lines.map((line, i) => ({
      key: i,
      x: ann.at[0],
      y: ann.at[1] + fs * 0.85 + i * fs * LINE_HEIGHT,
      text: line,
    })),
  };
}

@Component({
  selector: 'g[sld-free-annotation-layer]',
  imports: [CanvasEditorInitDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (items(); as list) {
      <svg:g class="ole-free-annotation-layer">
        @for (a of list; track a.id) {
          @switch (a.view) {
            @case ('rect') {
              @if (asRect(a); as r) {
                <svg:g [attr.data-annotation-id]="r.id" [attr.class]="r.cls" [attr.data-selected]="r.selected">
                  @if (r.fill) {
                    <svg:rect class="ole-ann-fill" [attr.x]="r.x" [attr.y]="r.y" [attr.width]="r.w" [attr.height]="r.h" />
                  }
                  <!-- Fat transparent border band — the grab/select target. Interior is
                       intentionally not hit so content inside a group frame stays
                       clickable. -->
                  <svg:rect class="ole-ann-shape-hit" [attr.x]="r.x" [attr.y]="r.y" [attr.width]="r.w" [attr.height]="r.h" />
                  <svg:rect
                    class="ole-ann-rect-border"
                    [attr.x]="r.x"
                    [attr.y]="r.y"
                    [attr.width]="r.w"
                    [attr.height]="r.h"
                    [attr.stroke-dasharray]="r.dash"
                    [attr.stroke-width]="r.sw"
                  />
                  @if (r.label; as l) {
                    <svg:text class="ole-ann-label" [attr.x]="l.x" [attr.y]="l.y" [attr.font-size]="labelFs">{{ l.text }}</svg:text>
                  }
                </svg:g>
              }
            }
            @case ('ellipse') {
              @if (asEllipse(a); as e) {
                <svg:g [attr.data-annotation-id]="e.id" [attr.class]="e.cls" [attr.data-selected]="e.selected">
                  @if (e.fill) {
                    <svg:ellipse class="ole-ann-fill" [attr.cx]="e.cx" [attr.cy]="e.cy" [attr.rx]="e.rx" [attr.ry]="e.ry" />
                  }
                  <!-- Border-band hit only, matching the rect: an ellipse drawn around a
                       group of devices must not swallow clicks on what it encircles. -->
                  <svg:ellipse class="ole-ann-shape-hit" [attr.cx]="e.cx" [attr.cy]="e.cy" [attr.rx]="e.rx" [attr.ry]="e.ry" />
                  <svg:ellipse
                    class="ole-ann-rect-border"
                    [attr.cx]="e.cx"
                    [attr.cy]="e.cy"
                    [attr.rx]="e.rx"
                    [attr.ry]="e.ry"
                    [attr.stroke-dasharray]="e.dash"
                    [attr.stroke-width]="e.sw"
                  />
                  @if (e.label; as l) {
                    <svg:text class="ole-ann-label" [attr.x]="l.x" [attr.y]="l.y" [attr.font-size]="labelFs">{{ l.text }}</svg:text>
                  }
                </svg:g>
              }
            }
            @case ('line') {
              @if (asLine(a); as ln) {
                <svg:g [attr.data-annotation-id]="ln.id" [attr.class]="ln.cls" [attr.data-selected]="ln.selected">
                  <svg:polyline class="ole-ann-shape-hit" [attr.points]="ln.points" />
                  <svg:polyline
                    class="ole-ann-line"
                    [attr.points]="ln.points"
                    [attr.stroke-dasharray]="ln.dash"
                    [attr.stroke-width]="ln.sw"
                  />
                  @for (tri of ln.arrows; track $index) {
                    <svg:polygon class="ole-ann-arrow" [attr.points]="tri" />
                  }
                </svg:g>
              }
            }
            @case ('table') {
              @if (asTable(a); as t) {
                <svg:g [attr.data-annotation-id]="t.id" [attr.class]="t.cls" [attr.data-selected]="t.selected">
                  @if (t.clips.length > 0) {
                    <svg:defs>
                      @for (c of t.clips; track c.id) {
                        <svg:clipPath [attr.id]="c.id">
                          <svg:rect [attr.x]="c.x" [attr.y]="c.y" [attr.width]="c.w" [attr.height]="c.h" />
                        </svg:clipPath>
                      }
                    </svg:defs>
                  }
                  <svg:rect class="ole-ann-table-bg" [attr.x]="t.x" [attr.y]="t.y" [attr.width]="t.w" [attr.height]="t.h" />
                  @if (t.grid) {
                    <svg:path class="ole-ann-table-grid" [attr.d]="t.grid" />
                  }
                  <svg:rect class="ole-ann-table-border" [attr.x]="t.x" [attr.y]="t.y" [attr.width]="t.w" [attr.height]="t.h" />
                  @for (tx of t.texts; track tx.key) {
                    <svg:text
                      class="ole-ann-table-text"
                      [attr.x]="tx.x"
                      [attr.y]="tx.y"
                      [attr.font-size]="t.fs"
                      [attr.clip-path]="tx.clip"
                    >{{ tx.text }}</svg:text>
                  }
                  @for (ed of t.editor; track ed.key) {
                    <svg:foreignObject
                      [attr.x]="ed.x"
                      [attr.y]="ed.y"
                      [attr.width]="ed.w"
                      [attr.height]="ed.h"
                      class="ole-ann-cell-edit-fo"
                    >
                      <input
                        #cellInput
                        sldCanvasEditorInit="input"
                        [sldEditorInitial]="ed.value"
                        (blur)="onCellBlur(cellInput, ed)"
                        (keydown)="onCellKeyDown($event, cellInput, ed)"
                        (pointerdown)="$event.stopPropagation()"
                        (mousedown)="$event.stopPropagation()"
                        style="width: 100%; height: 100%; box-sizing: border-box; border: 1px solid var(--selection); outline: none; background: var(--canvas-bg); color: var(--foreground)"
                        [style.font]="ed.font"
                        [style.padding]="cellPadding"
                      />
                    </svg:foreignObject>
                  }
                </svg:g>
              }
            }
            @case ('text') {
              @if (asText(a); as tv) {
                <svg:g [attr.data-annotation-id]="tv.id" [attr.class]="tv.cls" [attr.data-selected]="tv.selected">
                  <!-- Invisible hit-rect for easier dragging on whitespace within the text block. -->
                  <svg:rect
                    [attr.x]="tv.hx"
                    [attr.y]="tv.hy"
                    [attr.width]="tv.hw"
                    [attr.height]="tv.hh"
                    fill="transparent"
                    class="ole-free-annotation-hit"
                  />
                  @if (tv.selected) {
                    <svg:rect
                      [attr.x]="tv.hx"
                      [attr.y]="tv.hy"
                      [attr.width]="tv.hw"
                      [attr.height]="tv.hh"
                      class="ole-free-annotation-halo"
                    />
                  }
                  @for (line of tv.lines; track line.key) {
                    <svg:text
                      [attr.x]="line.x"
                      [attr.y]="line.y"
                      [attr.font-size]="tv.fs"
                      class="ole-free-annotation-text"
                    >{{ line.text }}</svg:text>
                  }
                </svg:g>
              }
            }
            @case ('editing') {
              @if (asEditing(a); as ev) {
                <svg:foreignObject
                  [attr.x]="ev.x"
                  [attr.y]="ev.y"
                  [attr.width]="editW"
                  [attr.height]="editH"
                  [attr.data-annotation-id]="ev.id"
                  class="ole-free-annotation-edit-fo"
                >
                  <!-- The pointer events handler in the tool dispatcher listens on
                       the host; stop it here so clicks inside the editor don't
                       commit and re-enter unexpectedly. -->
                  <div
                    #textEditor
                    contenteditable="true"
                    sldCanvasEditorInit="text"
                    [sldEditorInitial]="ev.ann.text"
                    (blur)="commitText(textEditor, ev.ann)"
                    (keydown)="onTextKeyDown($event, textEditor, ev.ann)"
                    (pointerdown)="$event.stopPropagation()"
                    (mousedown)="$event.stopPropagation()"
                    style="font-family: ui-sans-serif, system-ui, sans-serif; color: var(--foreground); background: var(--canvas-bg); outline: 1px dashed var(--selection); padding: 0 2px; white-space: pre-wrap; word-break: break-word; cursor: text"
                    [style.font-size.px]="ev.fs"
                    [style.line-height]="lineHeight"
                    [style.min-width.px]="ev.fs"
                    [style.min-height.px]="ev.fs * lineHeight"
                  ></div>
                </svg:foreignObject>
              }
            }
          }
        }
      </svg:g>
    }
  `,
})
export class SldFreeAnnotationLayer {
  private readonly store = injectEditorStore();
  private readonly annotations = select((s) => s.diagram.annotations);
  private readonly selected = select((s) => s.selectedAnnotations);
  private readonly editing = select((s) => s.editingAnnotation);
  private readonly editingCell = select((s) => s.editingCell);
  private readonly preview = select((s) => s.annotationPreview);

  protected readonly labelFs = DEFAULT_FONT_SIZE;
  protected readonly lineHeight = LINE_HEIGHT;
  protected readonly editW = EDIT_W;
  protected readonly editH = EDIT_H;
  protected readonly cellPadding = `0 ${TABLE_CELL_PAD_X}px`;

  protected readonly items = computed<AnnVm[] | null>(() => {
    const annotations = this.annotations();
    if (!annotations || annotations.length === 0) return null;
    const selectedSet = new Set(this.selected());
    const editing = this.editing();
    const editingCell = this.editingCell();
    const preview = this.preview();

    return annotations.map((a): AnnVm => {
      const eff: Annotation = preview?.id === a.id ? preview : a;
      const sel = selectedSet.has(a.id) ? 'true' : null;
      switch (annotationKind(eff)) {
        case 'rect':
          return rectVm(eff as RectAnnotation, sel);
        case 'ellipse':
          return ellipseVm(eff as EllipseAnnotation, sel);
        case 'line':
          return lineVm(eff as LineAnnotation, sel);
        case 'table':
          return tableVm(eff as TableAnnotation, sel, editing === a.id ? editingCell : null);
        default: {
          const t = eff as TextAnnotation;
          if (editing === a.id) {
            return {
              view: 'editing',
              id: t.id,
              cls: '',
              selected: sel,
              ann: t,
              x: t.at[0],
              y: t.at[1],
              fs: t.fontSize ?? DEFAULT_FONT_SIZE,
            };
          }
          return textVm(t, sel);
        }
      }
    });
  });

  // Narrowing helpers for the template.
  protected asRect(a: AnnVm): RectVm | null {
    return a.view === 'rect' ? a : null;
  }
  protected asEllipse(a: AnnVm): EllipseVm | null {
    return a.view === 'ellipse' ? a : null;
  }
  protected asLine(a: AnnVm): LineVm | null {
    return a.view === 'line' ? a : null;
  }
  protected asTable(a: AnnVm): TableVm | null {
    return a.view === 'table' ? a : null;
  }
  protected asText(a: AnnVm): TextVm | null {
    return a.view === 'text' ? a : null;
  }
  protected asEditing(a: AnnVm): EditingVm | null {
    return a.view === 'editing' ? a : null;
  }

  // -------------------------------------------------------------------------
  // Table cell editor (the original's `CellEditor`).
  //
  // Inline editor for one table cell. Spreadsheet-style keyboard flow:
  // Enter commits + moves down, Tab / Shift+Tab move across (wrapping rows),
  // Esc commits + closes; blur commits + closes. Each committed change is one
  // undo entry (no-ops don't dispatch).
  // -------------------------------------------------------------------------

  private commitCell(input: HTMLInputElement, ed: CellEditorVm): void {
    const store = this.store.getState();
    const { ann, row, col, value } = ed;
    const next = input.value ?? '';
    if (next !== value) {
      const cells = ann.cells.map((r) => [...r]);
      while (cells.length <= row) cells.push([]);
      cells[row][col] = next;
      store.updateAnnotation(ann.id, { cells });
    }
  }

  private closeCell(): void {
    this.store.getState().setEditingAnnotation(null);
  }

  private moveCellTo(ed: CellEditorVm, r: number, c: number): void {
    const rows = ed.ann.rowHeights.length;
    const cols = ed.ann.colWidths.length;
    if (c >= cols) {
      c = 0;
      r += 1;
    } else if (c < 0) {
      c = cols - 1;
      r -= 1;
    }
    if (r < 0 || r >= rows) {
      this.closeCell();
      return;
    }
    this.store.getState().setEditingCell([r, c]);
  }

  protected onCellBlur(input: HTMLInputElement, ed: CellEditorVm): void {
    this.commitCell(input, ed);
    this.closeCell();
  }

  protected onCellKeyDown(e: KeyboardEvent, input: HTMLInputElement, ed: CellEditorVm): void {
    const { row, col } = ed;
    if (e.key === 'Enter') {
      e.preventDefault();
      this.commitCell(input, ed);
      this.moveCellTo(ed, row + 1, col);
      return;
    }
    if (e.key === 'Tab') {
      e.preventDefault();
      this.commitCell(input, ed);
      this.moveCellTo(ed, row, e.shiftKey ? col - 1 : col + 1);
      return;
    }
    if (e.key === 'Escape') {
      e.preventDefault();
      // Cancel = discard: restore the pre-edit value so the commit is a no-op.
      input.value = ed.value;
      this.commitCell(input, ed);
      this.closeCell();
      return;
    }
    // Keep keystrokes away from global hotkeys (Delete, tool switches…).
    e.stopPropagation();
  }

  // -------------------------------------------------------------------------
  // Text note editor (the original's `EditingAnnotation`).
  // -------------------------------------------------------------------------

  protected commitText(el: HTMLDivElement, ann: TextAnnotation): void {
    const store = this.store.getState();
    const text = (el.innerText ?? '').replace(/ /g, ' ').trimEnd();
    if (text === '') {
      store.deleteAnnotation(ann.id);
    } else if (text !== ann.text) {
      store.updateAnnotation(ann.id, { text });
    }
    store.setEditingAnnotation(null);
    if (text !== '') store.setSelectedAnnotation(ann.id);
    // Hand control back to the select tool — text mode is for one-off drops.
    if (store.activeTool === 'text') store.setActiveTool('select');
  }

  protected onTextKeyDown(e: KeyboardEvent, el: HTMLDivElement, ann: TextAnnotation): void {
    if (e.key === 'Escape') {
      e.preventDefault();
      // Cancel = discard: restore the original text so the commit is a no-op
      // (an untouched brand-new empty note is cleaned up as before).
      el.innerText = ann.text;
      this.commitText(el, ann);
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      this.commitText(el, ann);
      return;
    }
    // Keep typing keys from leaking to global hotkeys (e.g. Delete deleting
    // the selection while the user is editing text).
    e.stopPropagation();
  }
}
