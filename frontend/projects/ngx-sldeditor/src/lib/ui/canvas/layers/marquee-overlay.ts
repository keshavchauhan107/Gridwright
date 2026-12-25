/**
 * Port of the React original's `canvas/MarqueeOverlay.tsx`.
 *
 * Renders the in-progress marquee selection rect. Subscribes directly to
 * `marquee-bus` to avoid going through the store for every pointermove.
 */

import { ChangeDetectionStrategy, Component, DestroyRef, inject, signal } from '@angular/core';
import { getMarquee, subscribeMarquee, type MarqueeRect } from '../../../core/canvas/marquee-bus';

@Component({
  selector: 'g[sld-marquee-overlay]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (rect(); as r) {
      @if (!(r.w === 0 && r.h === 0)) {
        <svg:rect
          class="ole-marquee"
          [attr.x]="r.x"
          [attr.y]="r.y"
          [attr.width]="r.w"
          [attr.height]="r.h"
          pointer-events="none"
        />
      }
    }
  `,
})
export class SldMarqueeOverlay {
  protected readonly rect = signal<MarqueeRect | null>(getMarquee());

  constructor() {
    const unsub = subscribeMarquee((r) => this.rect.set(r));
    inject(DestroyRef).onDestroy(unsub);
  }
}
