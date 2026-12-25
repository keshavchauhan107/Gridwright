/**
 * Host slot in the inspector.
 *
 * ```html
 * <sld-editor>
 *   <ng-template sldInspectorSection let-element>
 *     <my-equipment-properties [element]="element" />
 *   </ng-template>
 * </sld-editor>
 * ```
 *
 * The template is rendered inside the element inspector (below name / colour /
 * state, above the symbol parameters) whenever exactly one element is
 * selected, with the selected `Element` as the implicit context. Use it for
 * properties that live in the host application (an equipment library, an
 * asset register …). With `features.symbolParams: false` the built-in symbol
 * parameter form is hidden, so the host section replaces it.
 */

import { Directive, TemplateRef, inject } from '@angular/core';
import type { Element } from '../../core/model';

export interface SldInspectorSectionContext {
  /** The selected element (also available as `let-element`). */
  $implicit: Element;
  element: Element;
}

@Directive({ selector: 'ng-template[sldInspectorSection]' })
export class SldInspectorSection {
  readonly template = inject<TemplateRef<SldInspectorSectionContext>>(TemplateRef);

  static ngTemplateContextGuard(
    _dir: SldInspectorSection,
    ctx: unknown,
  ): ctx is SldInspectorSectionContext {
    return true;
  }
}
