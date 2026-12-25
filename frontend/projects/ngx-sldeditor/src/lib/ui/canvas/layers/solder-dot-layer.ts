/**
 * Port of `SolderDotLayer` from the React original's
 * `canvas/CircuitMarksLayer.tsx` (canvas side of `lib/circuit-marks.ts`,
 * which the SVG and DXF exporters share).
 *
 * The solder dots a circuit diagram adds to the junction dots: a T at a
 * device pin, a tap off a bus. Renders nothing for a single-line document.
 * Takes no pointer events: it is ink, not a handle.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { circuitSolderDots } from '../../../core/lib/circuit-marks';
import { select } from '../../store/store-signal';

/** Matches the junction layer's dot. */
const DOT_R = 2.5;

@Component({
  selector: 'g[sld-solder-dot-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-solder-dot-layer', 'pointer-events': 'none' },
  template: `
    @for (d of dots(); track d[0] + ',' + d[1]) {
      <svg:circle [attr.cx]="d[0]" [attr.cy]="d[1]" [attr.r]="dotR" class="ole-solder-dot" />
    }
  `,
})
export class SldSolderDotLayer {
  private readonly internal = select((s) => s.internal);
  protected readonly dotR = DOT_R;
  protected readonly dots = computed(() => circuitSolderDots(this.internal()));
}
