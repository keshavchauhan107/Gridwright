/**
 * Port of the React original's `canvas/BusbarPreview.tsx`.
 *
 * Live preview for the busbar tool. Snaps the cursor to the dominant axis
 * (horizontal or vertical) so users see exactly the line that will be
 * created on pointerup.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { select } from '../../store/store-signal';

@Component({
  selector: 'g[sld-busbar-preview]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (vm(); as v) {
      <svg:g class="ole-busbar-preview" pointer-events="none">
        <svg:line
          [attr.x1]="v.sx"
          [attr.y1]="v.sy"
          [attr.x2]="v.endX"
          [attr.y2]="v.endY"
          class="ole-busbar-preview-line"
        />
        <svg:circle [attr.cx]="v.sx" [attr.cy]="v.sy" r="3.5" class="ole-busbar-preview-anchor" />
        <svg:circle [attr.cx]="v.endX" [attr.cy]="v.endY" r="3.5" class="ole-busbar-preview-anchor" />
      </svg:g>
    }
  `,
})
export class SldBusbarPreview {
  private readonly start = select((s) => s.busbarDrawStart);
  private readonly cursor = select((s) => s.cursorSvg);

  protected readonly vm = computed(() => {
    const start = this.start();
    const cursor = this.cursor();
    if (!start || !cursor) return null;

    const dx = cursor[0] - start[0];
    const dy = cursor[1] - start[1];
    const horizontal = Math.abs(dx) >= Math.abs(dy);
    const endX = horizontal ? cursor[0] : start[0];
    const endY = horizontal ? start[1] : cursor[1];
    return { sx: start[0], sy: start[1], endX, endY };
  });
}
