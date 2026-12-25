/**
 * Port of the React original's `canvas/SheetLayer.tsx`.
 *
 * Drawing sheets (图纸页) on the canvas: outer border, inner border, title
 * block and its text, for every sheet in `diagram.sheets`. The bottom-most
 * drawn layer — a frame sits under the drawing, never over it.
 *
 * Geometry comes from `sheetPrimitives` and nothing else, the same function
 * every exporter renders from, so the frame on screen and the page on paper
 * cannot disagree. This layer only decides colour and pointer behaviour.
 *
 * Pointer behaviour (see `sheet-hit.ts` for why): the paper is click-through;
 * only the two border lines (a fat transparent stroke, fixed in SCREEN px so
 * it stays grabbable at any zoom) and the title block take the pointer, and
 * only under the select tool — any other tool, and the read-only viewer
 * (pan only), clicks straight through to the canvas.
 */

import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { sheetFieldLabels, sheetOfText } from '../../../core/i18n/sheet-labels';
import { sheetPrimitives, type SheetPrimitives } from '../../../core/model/sheet-render';
import { select } from '../../store/store-signal';
import { SldI18n } from '../../i18n/i18n.service';

/** Width of the invisible border grab band, screen px (non-scaling stroke). */
const BORDER_HIT_PX = 10;

interface SheetVm {
  id: string;
  selected: boolean;
  p: SheetPrimitives;
  outer: SheetPrimitives['rects'][number];
}

@Component({
  selector: 'g[sld-sheet-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-sheet-layer' },
  template: `
    @for (s of items(); track s.id) {
      <svg:g class="ole-sheet" [attr.data-sheet-id]="s.id" [attr.data-selected]="s.selected ? 'true' : null">
        @for (r of s.p.rects; track $index) {
          <svg:rect
            class="ole-sheet-border"
            [attr.x]="r.x"
            [attr.y]="r.y"
            [attr.width]="r.w"
            [attr.height]="r.h"
            [attr.stroke-width]="r.stroke"
          />
        }
        @for (l of s.p.lines; track $index) {
          <svg:line
            class="ole-sheet-line"
            [attr.x1]="l.x1"
            [attr.y1]="l.y1"
            [attr.x2]="l.x2"
            [attr.y2]="l.y2"
            [attr.stroke-width]="l.stroke"
          />
        }
        @for (t of s.p.texts; track $index) {
          <svg:text
            [attr.class]="t.role === 'label' ? 'ole-sheet-label' : 'ole-sheet-value'"
            [attr.x]="t.x"
            [attr.y]="t.y"
            [attr.font-size]="t.size"
          >{{ t.text }}</svg:text>
        }
        @if (s.selected) {
          <!-- The printed border is a ~1 unit hairline that vanishes when
               zoomed out to see several pages; a screen-px outline keeps the
               selection legible at any zoom. -->
          <svg:rect
            class="ole-sheet-halo"
            [attr.x]="s.outer.x"
            [attr.y]="s.outer.y"
            [attr.width]="s.outer.w"
            [attr.height]="s.outer.h"
            vector-effect="non-scaling-stroke"
          />
        }
        <!-- Hit targets last so they sit over the glyphs. Same geometry as
             the visible rects, so a fit over [data-sheet-id] measures
             the paper, not a padded box. -->
        <svg:rect
          class="ole-sheet-title-hit"
          [attr.x]="s.p.titleBlock.x"
          [attr.y]="s.p.titleBlock.y"
          [attr.width]="s.p.titleBlock.w"
          [attr.height]="s.p.titleBlock.h"
        />
        @for (r of s.p.rects; track $index) {
          <svg:rect
            class="ole-sheet-hit"
            [attr.x]="r.x"
            [attr.y]="r.y"
            [attr.width]="r.w"
            [attr.height]="r.h"
            [attr.stroke-width]="borderHitPx"
            vector-effect="non-scaling-stroke"
          />
        }
      </svg:g>
    }
  `,
})
export class SldSheetLayer {
  private readonly sheets = select((s) => s.diagram.sheets);
  private readonly shared = select((s) => s.diagram.meta?.titleBlock);
  private readonly selectedSheet = select((s) => s.selectedSheet);
  private readonly i18n = inject(SldI18n);
  protected readonly borderHitPx = BORDER_HIT_PX;

  protected readonly items = computed<SheetVm[]>(() => {
    const sheets = this.sheets();
    // `sheetFieldLabels()` reads the locale imperatively; reading the locale
    // signal here is what makes the title block re-translate when the user
    // switches language.
    this.i18n.locale();
    if (!sheets?.length) return [];
    const shared = this.shared();
    const selectedSheet = this.selectedSheet();
    const labels = sheetFieldLabels();
    const total = sheets.length;
    return sheets.map((sheet, i) => {
      const p = sheetPrimitives(sheet, shared, labels, sheetOfText(i + 1, total));
      return { id: sheet.id, selected: selectedSheet === sheet.id, p, outer: p.rects[0] };
    });
  });
}
