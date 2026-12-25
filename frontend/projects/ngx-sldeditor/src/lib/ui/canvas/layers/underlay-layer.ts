/**
 * Underlay: one image drawn in world coordinates below everything else (the
 * scanned drawing a diagram was traced from, a site plan …). Not part of the
 * React original. Never interactive (`pointer-events: none`), never exported.
 */

import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import type { Underlay } from '../../../core/model';

@Component({
  selector: 'g[sld-underlay-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-underlay-layer' },
  template: `
    @if (vm(); as u) {
      <svg:image
        class="ole-underlay"
        [attr.href]="u.href"
        [attr.x]="u.x"
        [attr.y]="u.y"
        [attr.width]="u.w"
        [attr.height]="u.h"
        [attr.opacity]="u.opacity"
        preserveAspectRatio="none"
        pointer-events="none"
      />
    }
  `,
})
export class SldUnderlayLayer {
  readonly underlay = input<Underlay | null | undefined>(null);

  protected readonly vm = computed(() => {
    const u = this.underlay();
    if (!u || !u.href || !(u.width > 0) || !(u.height > 0)) return null;
    const scale = typeof u.scale === 'number' && u.scale > 0 ? u.scale : 1;
    const opacity = typeof u.opacity === 'number' ? Math.min(1, Math.max(0, u.opacity)) : 0.35;
    return {
      href: u.href,
      x: u.at?.[0] ?? 0,
      y: u.at?.[1] ?? 0,
      w: u.width * scale,
      h: u.height * scale,
      opacity,
    };
  });
}
