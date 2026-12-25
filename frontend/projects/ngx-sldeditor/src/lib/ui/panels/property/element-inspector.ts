/**
 * Element inspector — the single-element branch of the React original's
 * `PropertyPanel`: name, label visibility, note, colour, size, pin numbers,
 * off-page partner, library state and params.
 *
 * The parent re-creates this component per element id (the original keyed
 * it), so drafts can never leak from one element to the next.
 */

import { NgTemplateOutlet } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
} from '@angular/core';
import { libraryById } from '../../../core/element-library';
import type { DiagramColor, ElementId } from '../../../core/model';
import { nameLines } from '../../../core/lib/element-labels';
import { isContinuation } from '../../../core/lib/kind-families';
import { SldEditorContext } from '../../editor/editor-context';
import { SldI18n } from '../../i18n/i18n.service';
import { injectEditorStore, select } from '../../store/store-signal';
import {
  SldKindFamilyRow,
  SldParamsSection,
  SldPartnerRow,
  SldPinNumbersSection,
  SldSizeRow,
  SldStateField,
} from './element-rows';
import {
  SldColorRow,
  SldPropField,
  SldTextAreaRow,
  SldTextRow,
  SldToggleButton,
} from './fields';

@Component({
  selector: 'sld-prop-element',
  imports: [
    NgTemplateOutlet,
    SldKindFamilyRow,
    SldTextRow,
    SldPropField,
    SldToggleButton,
    SldTextAreaRow,
    SldColorRow,
    SldSizeRow,
    SldPinNumbersSection,
    SldPartnerRow,
    SldStateField,
    SldParamsSection,
  ],
  template: `
    @if (element(); as el) {
      <div class="flex flex-col gap-2.5 overflow-y-auto px-3 py-3 text-xs">
        <sld-prop-kind-family-row [elementId]="elementId()" [kind]="el.kind" />
        <!--
          A device tag is routinely stacked ("QF1" over "630A/25kA"). This is
          the same field as the canvas in-place editor and must behave the
          same way (Enter done, Shift+Enter new line), or a name typed on the
          canvas comes back here as one run-on line the moment anything else
          is edited.
        -->
        <sld-prop-text-row
          [label]="i18n.t('props.name')"
          [value]="el.name ?? ''"
          [placeholder]="el.id"
          [multiline]="true"
          [commit]="commitName"
        />
        <sld-prop-field [label]="i18n.t('props.label')">
          <sld-prop-toggle [active]="!el.labelHidden" (toggled)="toggleLabel()">
            {{ el.labelHidden ? i18n.t('props.labelHidden') : i18n.t('props.labelShown') }}
          </sld-prop-toggle>
        </sld-prop-field>
        <sld-prop-textarea-row
          [label]="i18n.t('props.note')"
          [value]="el.note ?? ''"
          [commit]="commitNote"
        />
        <sld-prop-color-row
          [label]="i18n.t('props.color')"
          [value]="el.color"
          (changed)="setColor($event)"
        />
        @if (lib()) {
          <sld-prop-size-row [elementId]="elementId()" />
        }
        <sld-prop-pin-numbers [elementId]="elementId()" [element]="el" />
        @if (continuation()) {
          <sld-prop-partner-row [elementId]="elementId()" [name]="el.name" />
        }
        @if (lib()?.state; as state) {
          @if (state.length > 0) {
            <div class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
              @for (field of state; track field.name) {
                <sld-prop-state-field [elementId]="elementId()" [element]="el" [field]="field" />
              }
            </div>
          }
        }
        <!-- Host extension: the host's section (\`sldInspectorSection\`) sits where
             the element's parameters start, in the same section style. -->
        @if (hostSection(); as tpl) {
          <div data-sld-host-section class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
            <ng-container *ngTemplateOutlet="tpl; context: { $implicit: el, element: el }" />
          </div>
        }
        @if (symbolParams()) {
          <sld-prop-params-section
            [elementId]="elementId()"
            [element]="el"
            [schema]="lib()?.params ?? []"
          />
        }
      </div>
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldElementInspector {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  private readonly ctx = inject(SldEditorContext, { optional: true });
  protected readonly hostSection = computed(() => this.ctx?.inspectorSection() ?? null);
  protected readonly symbolParams = computed(() => this.ctx?.feature('symbolParams') ?? true);
  readonly elementId = input.required<ElementId>();

  private readonly elements = select((s) => s.diagram.elements);
  protected readonly element = computed(() =>
    this.elements().find((e) => e.id === this.elementId()),
  );
  protected readonly lib = computed(() => {
    const el = this.element();
    return el ? libraryById[el.kind] : undefined;
  });
  protected readonly continuation = computed(() => {
    const el = this.element();
    return !!el && isContinuation(el.kind);
  });

  protected readonly commitName = (v: string): void => {
    const next = nameLines(v, '').join('\n');
    this.store
      .getState()
      .updateElement(this.elementId(), { name: next === '' ? undefined : next });
  };

  protected readonly commitNote = (v: string): void => {
    this.store
      .getState()
      .updateElement(this.elementId(), { note: v.trim() === '' ? undefined : v.trim() });
  };

  protected toggleLabel(): void {
    const el = this.element();
    if (!el) return;
    this.store
      .getState()
      .updateElement(this.elementId(), { labelHidden: el.labelHidden ? undefined : true });
  }

  protected setColor(c: DiagramColor): void {
    this.store
      .getState()
      .updateElement(this.elementId(), { color: c === 'default' ? undefined : c });
  }
}
