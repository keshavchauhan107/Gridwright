/**
 * Annotation inspector — per-type controls for text / rect / ellipse / line /
 * table (ports of `AnnotationPanel` and `StrokeRows` from the React
 * original's `PropertyPanel.tsx`). Re-created per annotation id by the parent.
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
  output,
} from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import {
  annotationKind,
  type AnnotationId,
  type AnnotationPatch,
  type AnnotationStroke,
  type AnnotationStrokeWidth,
  type BoxAnnotation,
  type DiagramColor,
  type LineAnnotation,
  type TableAnnotation,
  type TextAnnotation,
} from '../../../core/model';
import { SldI18n } from '../../i18n/i18n.service';
import { injectEditorStore, select } from '../../store/store-signal';
import {
  SldColorRow,
  SldFontSizeRow,
  SldSegRow,
  SldStepperRow,
  SldTextRow,
  type SegOption,
} from './fields';
import { resizeTableCols, resizeTableRows } from './table-resize';

type Patch = Record<string, unknown>;

/** Stroke style + weight — shared by every shape that has a stroke. */
@Component({
  selector: 'sld-prop-stroke-rows',
  imports: [SldSegRow],
  template: `
    <sld-prop-seg-row
      [label]="i18n.t('props.annStroke')"
      [value]="stroke() ?? defaultStroke()"
      [options]="strokeOptions()"
      (changed)="patch.emit({ stroke: $event })"
    />
    <sld-prop-seg-row
      [label]="i18n.t('props.annStrokeWidth')"
      [value]="widthValue()"
      [options]="widthOptions()"
      (changed)="patch.emit({ strokeWidth: toNumber($event) })"
    />
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldStrokeRows {
  protected readonly i18n = inject(SldI18n);
  readonly stroke = input<AnnotationStroke | undefined>(undefined);
  readonly strokeWidth = input<AnnotationStrokeWidth | undefined>(undefined);
  readonly defaultStroke = input.required<AnnotationStroke>();
  readonly patch = output<Patch>();

  protected readonly widthValue = computed(() => String(this.strokeWidth() ?? 1));
  protected readonly toNumber = Number;
  protected readonly strokeOptions = computed<SegOption[]>(() => [
    { value: 'solid', label: this.i18n.t('props.annStrokeSolid'), glyph: { width: 1.5 } },
    { value: 'dashed', label: this.i18n.t('props.annStrokeDashed'), glyph: { width: 1.5, dash: '5 3' } },
    { value: 'dotted', label: this.i18n.t('props.annStrokeDotted'), glyph: { width: 1.5, dash: '0.1 3' } },
  ]);
  protected readonly widthOptions = computed<SegOption[]>(() => [
    { value: '1', label: this.i18n.t('props.annWidthThin'), glyph: { width: 1 } },
    { value: '2', label: this.i18n.t('props.annWidthMedium'), glyph: { width: 2.5 } },
    { value: '3', label: this.i18n.t('props.annWidthThick'), glyph: { width: 4 } },
  ]);
}

@Component({
  selector: 'sld-prop-annotation',
  imports: [NgTemplateOutlet, SldTextRow, SldColorRow, SldStrokeRows, SldSegRow, SldStepperRow, SldFontSizeRow],
  template: `
    @if (ann(); as a) {
      <div class="flex flex-col gap-2.5 px-3 py-3 text-xs">
        <!-- Rect and ellipse expose the same controls; only the stroke default
             differs (a rect is a group frame, an ellipse is a drawn shape). -->
        @switch (kind()) {
          @case ('rect') {
            <ng-container *ngTemplateOutlet="box; context: { $implicit: asBox(a) }" />
          }
          @case ('ellipse') {
            <ng-container *ngTemplateOutlet="box; context: { $implicit: asBox(a) }" />
          }
          @case ('line') {
            <sld-prop-color-row
              [label]="i18n.t('props.color')"
              [value]="asLine(a).color"
              (changed)="setColor($event)"
            />
            <sld-prop-stroke-rows
              [stroke]="asLine(a).stroke"
              [strokeWidth]="asLine(a).strokeWidth"
              defaultStroke="solid"
              (patch)="patch($event)"
            />
            <sld-prop-seg-row
              [label]="i18n.t('props.annArrow')"
              [value]="asLine(a).arrow ?? 'none'"
              [options]="arrowOptions()"
              (changed)="patch({ arrow: $event === 'none' ? undefined : $event })"
            />
          }
          @case ('table') {
            <sld-prop-stepper-row
              [label]="i18n.t('props.annRows')"
              [value]="asTable(a).rowHeights.length"
              [min]="1"
              (changed)="patch(resizeRows(asTable(a), $event))"
            />
            <sld-prop-stepper-row
              [label]="i18n.t('props.annCols')"
              [value]="asTable(a).colWidths.length"
              [min]="1"
              (changed)="patch(resizeCols(asTable(a), $event))"
            />
            <sld-prop-color-row
              [label]="i18n.t('props.color')"
              [value]="asTable(a).color"
              (changed)="setColor($event)"
            />
            <sld-prop-font-size-row
              [label]="i18n.t('props.annFontSize')"
              [value]="asTable(a).fontSize"
              [commit]="setFontSize"
            />
          }
          @default {
            <sld-prop-color-row
              [label]="i18n.t('props.color')"
              [value]="asText(a).color"
              (changed)="setColor($event)"
            />
            <sld-prop-font-size-row
              [label]="i18n.t('props.annFontSize')"
              [value]="asText(a).fontSize"
              [commit]="setFontSize"
            />
          }
        }
      </div>
    } @else {
      <div class="px-4 py-5 text-center text-xs text-muted-foreground">
        {{ i18n.t('props.annNotFound', { id: annId() }) }}
      </div>
    }

    <ng-template #box let-r>
      <sld-prop-text-row
        [label]="i18n.t('props.annLabel')"
        [value]="r.label ?? ''"
        [placeholder]="i18n.t('props.annLabelPlaceholder')"
        [commit]="setLabel"
      />
      <sld-prop-color-row
        [label]="i18n.t('props.color')"
        [value]="r.color"
        (changed)="setColor($event)"
      />
      <sld-prop-stroke-rows
        [stroke]="r.stroke"
        [strokeWidth]="r.strokeWidth"
        [defaultStroke]="kind() === 'rect' ? 'dashed' : 'solid'"
        (patch)="patch($event)"
      />
      <sld-prop-seg-row
        [label]="i18n.t('props.annFill')"
        [value]="r.fill ?? 'none'"
        [options]="fillOptions()"
        (changed)="patch({ fill: $event === 'none' ? undefined : $event })"
      />
    </ng-template>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldAnnotationInspector {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly annId = input.required<AnnotationId>();

  private readonly annotations = select((s) => s.diagram.annotations);
  protected readonly ann = computed(() =>
    (this.annotations() ?? []).find((a) => a.id === this.annId()),
  );
  protected readonly kind = computed(() => {
    const a = this.ann();
    return a ? annotationKind(a) : undefined;
  });

  protected readonly fillOptions = computed<SegOption[]>(() => [
    { value: 'none', label: this.i18n.t('props.annFillNone') },
    { value: 'tint', label: this.i18n.t('props.annFillTint') },
  ]);
  protected readonly arrowOptions = computed<SegOption[]>(() => [
    { value: 'none', label: this.i18n.t('props.annArrowNone') },
    { value: 'end', label: this.i18n.t('props.annArrowEnd') },
    { value: 'both', label: this.i18n.t('props.annArrowBoth') },
  ]);

  protected readonly resizeRows = resizeTableRows;
  protected readonly resizeCols = resizeTableCols;

  protected asBox(a: unknown): BoxAnnotation {
    return a as BoxAnnotation;
  }
  protected asLine(a: unknown): LineAnnotation {
    return a as LineAnnotation;
  }
  protected asTable(a: unknown): TableAnnotation {
    return a as TableAnnotation;
  }
  protected asText(a: unknown): TextAnnotation {
    return a as TextAnnotation;
  }

  protected patch(p: Patch): void {
    this.store.getState().updateAnnotation(this.annId(), p as AnnotationPatch);
  }

  protected setColor(c: DiagramColor): void {
    this.patch({ color: c === 'default' ? undefined : c });
  }

  protected readonly setLabel = (v: string): void => {
    this.patch({ label: v.trim() === '' ? undefined : v.trim() });
  };

  protected readonly setFontSize = (fs: number | undefined): void => {
    this.patch({ fontSize: fs });
  };
}
