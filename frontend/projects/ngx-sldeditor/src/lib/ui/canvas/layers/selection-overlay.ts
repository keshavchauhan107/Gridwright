/**
 * Port of the React original's `canvas/SelectionOverlay.tsx`.
 *
 * Renders a non-scaling stroke rect around every selected element / bus
 * using the library viewBox (devices) or BusGeometry (buses) as the base
 * bbox, then applying the same transform.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { transformAttr } from '../../../core/canvas/transform-attr';
import { injectRuntime, select } from '../../store/store-signal';

interface SelRectVm {
  id: string;
  x: number;
  y: number;
  w: number;
  h: number;
  transform: string | null;
}

@Component({
  selector: 'g[sld-selection-overlay]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (hasSelection()) {
      <svg:g class="ole-selection-overlay" pointer-events="none">
        @for (r of rects(); track r.id) {
          <svg:rect
            [attr.x]="r.x"
            [attr.y]="r.y"
            [attr.width]="r.w"
            [attr.height]="r.h"
            fill="none"
            class="ole-selection-rect"
            [attr.transform]="r.transform"
          />
        }
      </svg:g>
    }
  `,
})
export class SldSelectionOverlay {
  private readonly selection = select((s) => s.selection);
  private readonly elements = select((s) => s.internal.elements);
  private readonly layout = select((s) => s.internal.layout);
  private readonly buses = select((s) => s.internal.buses);
  private readonly runtime = injectRuntime();

  protected readonly hasSelection = computed(() => this.selection().length > 0);

  protected readonly rects = computed<SelRectVm[]>(() => {
    const elements = this.elements();
    const layout = this.layout();
    const buses = this.buses();
    const runtime = this.runtime().props;
    const out: SelRectVm[] = [];
    for (const id of this.selection()) {
      if (runtime[id]?.visible === false) continue;
      const rb = buses.get(id);
      if (rb) {
        const { axis, at, span } = rb.geometry;
        const half = span / 2;
        const x = axis === 'x' ? at[0] - half : at[0] - 4;
        const y = axis === 'x' ? at[1] - 4 : at[1] - half;
        const w = axis === 'x' ? span : 8;
        const h = axis === 'x' ? 8 : span;
        out.push({ id, x, y, w, h, transform: null });
        continue;
      }
      const re = elements.get(id);
      const place = layout.get(id);
      if (!re?.libraryDef || !place) continue;
      const bb = parseViewBox(re.libraryDef.viewBox);
      if (!bb) continue;
      out.push({ id, x: bb.x, y: bb.y, w: bb.w, h: bb.h, transform: transformAttr(place) });
    }
    return out;
  });
}

function parseViewBox(s: string): { x: number; y: number; w: number; h: number } | null {
  const parts = s.trim().split(/\s+/).map(Number);
  if (parts.length !== 4 || parts.some((n) => Number.isNaN(n))) return null;
  return { x: parts[0], y: parts[1], w: parts[2], h: parts[3] };
}
