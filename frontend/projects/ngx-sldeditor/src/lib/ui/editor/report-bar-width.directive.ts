/**
 * `[sldReportBarWidth]="'bar'"` — port of the original's
 * `useReportBarWidth(part, ref)` (hooks/bottom-bar.ts): reports the element's
 * border-box width to the editor's bottom-row fit, tagged with the mode it
 * was rendered in, and marks it `data-ole-bottom-chrome` (how Fit view finds
 * the bottom row and keeps the drawing clear of it).
 *
 * Nothing is reported on destroy: a piece only disappears in `dense` (folded
 * into the unified bar), which never consults the cache.
 */

import {
  DestroyRef,
  Directive,
  ElementRef,
  afterRenderEffect,
  inject,
  input,
  untracked,
} from '@angular/core';
import type { BarPart } from '../../core/hooks/bottom-bar';
import { SldEditorContext } from './editor-context';

@Directive({
  selector: '[sldReportBarWidth]',
  host: { '[attr.data-ole-bottom-chrome]': 'part()' },
})
export class SldReportBarWidth {
  readonly part = input.required<BarPart>({ alias: 'sldReportBarWidth' });

  constructor() {
    const ctx = inject(SldEditorContext);
    const el = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;
    const apply = () => ctx.reportBar(this.part(), untracked(ctx.barMode), el.offsetWidth);
    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(() => untracked(apply));
      ro.observe(el);
      inject(DestroyRef).onDestroy(() => ro.disconnect());
    }
    // A mode switch can change the width without resizing the element box the
    // observer watches (same width, different content); re-report every mode.
    afterRenderEffect(() => {
      ctx.barMode();
      this.part();
      untracked(apply);
    });
  }
}
