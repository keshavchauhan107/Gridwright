/**
 * Mount-time setup for the in-canvas text editors of `FreeAnnotationLayer`
 * (the React original's `defaultValue` / initial text child + its focus
 * `useEffect`).
 *
 * - `text` mode (contenteditable note editor): seeds the text once, then
 *   focuses and selects all of it so users can immediately type to replace
 *   placeholder content (matches Figma / Keynote text-tool flow).
 * - `input` mode (table cell editor): seeds `value` once (uncontrolled, like
 *   React's `defaultValue`), then focuses and selects it.
 *
 * The content is written once, never re-bound: a re-render while the user
 * types must not clobber what they typed.
 */

import { Directive, ElementRef, afterNextRender, inject, input, type OnInit } from '@angular/core';

@Directive({
  selector: '[sldCanvasEditorInit]',
})
export class CanvasEditorInitDirective implements OnInit {
  readonly mode = input.required<'text' | 'input'>({ alias: 'sldCanvasEditorInit' });
  readonly initial = input<string>('', { alias: 'sldEditorInitial' });

  private readonly el = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;

  constructor() {
    afterNextRender(() => {
      const el = this.el;
      if (!el.isConnected) return;
      if (this.mode() === 'input') {
        const inp = el as HTMLInputElement;
        inp.focus();
        inp.select();
        return;
      }
      el.focus();
      // Place caret at end and select-all so users can immediately type to
      // replace placeholder content (matches Figma / Keynote text-tool flow).
      const range = document.createRange();
      range.selectNodeContents(el);
      const sel = window.getSelection();
      sel?.removeAllRanges();
      sel?.addRange(range);
    });
  }

  ngOnInit(): void {
    if (this.mode() === 'input') (this.el as HTMLInputElement).value = this.initial();
    else this.el.textContent = this.initial();
  }
}
