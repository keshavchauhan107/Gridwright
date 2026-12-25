/**
 * Port of `BusNameLayer` from the React original's
 * `canvas/CircuitMarksLayer.tsx` (canvas side of `lib/circuit-marks.ts`,
 * which the SVG and DXF exporters share).
 *
 * Supply-rail names (L, N, +24V…) at the start of each named bus, in the
 * element-label type. Hidden with the other labels at label mode 'off'.
 * Renders nothing for a single-line document. Takes no pointer events: it is
 * ink, not a handle.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { placeBusNames } from '../../../core/lib/circuit-marks';
import { inkClass } from '../../../core/lib/colors';
import { resolveLabelFontSize } from '../../../core/lib/element-labels';
import { injectRuntime, select } from '../../store/store-signal';

@Component({
  selector: 'g[sld-bus-name-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'ole-annotation-layer ole-bus-name-layer',
    'pointer-events': 'none',
    '[style.--ole-label-font-size]': 'labelFsPx()',
  },
  template: `
    @for (n of names(); track n.busId) {
      <svg:text
        [attr.data-bus-name]="n.busId"
        [attr.x]="n.x"
        [attr.y]="n.y"
        [attr.text-anchor]="n.anchor"
        [attr.class]="n.cls"
      >{{ n.text }}</svg:text>
    }
  `,
})
export class SldBusNameLayer {
  private readonly internal = select((s) => s.internal);
  private readonly off = select((s) => s.diagram.meta?.labelMode === 'off');
  private readonly labelFs = select((s) => resolveLabelFontSize(s.diagram.meta?.labelFontSize));
  private readonly runtime = injectRuntime();

  protected readonly labelFsPx = computed(() => `${this.labelFs()}px`);
  protected readonly names = computed(() => {
    if (this.off()) return [];
    const runtime = this.runtime().props;
    return placeBusNames(this.internal(), this.labelFs())
      .filter((n) => runtime[n.busId]?.visible !== false)
      .map((n) => ({ ...n, cls: [inkClass(n.color), 'ole-annotation-text'].filter(Boolean).join(' ') }));
  });
}
