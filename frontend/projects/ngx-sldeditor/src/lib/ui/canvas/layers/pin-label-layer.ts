/**
 * Port of `PinLabelLayer` from the React original's
 * `canvas/CircuitMarksLayer.tsx` (canvas side of `lib/circuit-marks.ts`,
 * which the SVG and DXF exporters share).
 *
 * Pin designations (A1/A2, 13/14…) beside every terminal, upright whatever
 * the symbol's rotation. Hidden with the other labels at label mode 'off'.
 * Renders nothing for a single-line document. Takes no pointer events: it is
 * ink, not a handle.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { pinLabelFontSize, placePinLabels } from '../../../core/lib/circuit-marks';
import { resolveLabelFontSize } from '../../../core/lib/element-labels';
import { injectRuntime, select } from '../../store/store-signal';

@Component({
  selector: 'g[sld-pin-label-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'ole-pin-label-layer',
    'pointer-events': 'none',
    '[style.font-size.px]': 'fontSize()',
  },
  template: `
    @for (p of pins(); track p.ref) {
      <svg:text
        [attr.data-pin-label]="p.ref"
        [attr.x]="p.x"
        [attr.y]="p.y"
        [attr.text-anchor]="p.anchor"
        class="ole-pin-label"
      >{{ p.text }}</svg:text>
    }
  `,
})
export class SldPinLabelLayer {
  private readonly internal = select((s) => s.internal);
  private readonly off = select((s) => s.diagram.meta?.labelMode === 'off');
  private readonly labelFs = select((s) => resolveLabelFontSize(s.diagram.meta?.labelFontSize));
  private readonly runtime = injectRuntime();

  protected readonly fontSize = computed(() => pinLabelFontSize(this.labelFs()));
  protected readonly pins = computed(() => {
    if (this.off()) return [];
    const runtime = this.runtime().props;
    return placePinLabels(this.internal(), this.labelFs(), (id) => runtime[id]?.visible === false);
  });
}
