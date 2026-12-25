/**
 * `[sldSvgContent]="markup"` — writes trusted SVG markup into an SVG element.
 *
 * Angular's `[innerHTML]` runs the HTML sanitizer, which strips SVG children,
 * so library symbols (build-time content from `core/element-library`, or a
 * document's custom kinds that already went through `sanitizeSymbolSvg`) are
 * written directly — exactly what the React original's
 * `dangerouslySetInnerHTML` does. The DOM is only touched when the markup
 * string changes, so a re-render never swaps nodes out from under the
 * pointer (see the note in the original `ElementLayer`).
 */

import { Directive, ElementRef, effect, inject, input } from '@angular/core';

@Directive({
  selector: '[sldSvgContent]',
})
export class SvgContentDirective {
  readonly content = input<string | null | undefined>(null, { alias: 'sldSvgContent' });

  constructor() {
    const el = inject(ElementRef<Element>).nativeElement as Element;
    let last: string | undefined;
    effect(() => {
      const next = this.content() ?? '';
      if (next === last) return;
      last = next;
      el.innerHTML = next;
    });
  }
}
