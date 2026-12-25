/**
 * `<sld-annotation-edit-toolbar>` — floating Done / Cancel controls shown
 * while an annotation is being edited inline (a text note or a table cell).
 * Port of the React original's `components/AnnotationEditToolbar.tsx`.
 *
 * Gives a discoverable, mouse-driven way to finish editing beyond the Enter /
 * Esc keys — the same follow-the-work pattern as the contextual toolbar (rAF +
 * DOM transform, no signal writes in the hot loop).
 *
 * Both buttons `preventDefault` on mousedown so pressing them does not blur
 * the inline editor first — otherwise the editor's own blur handler would
 * commit before Cancel could restore the original value. The click handlers
 * then act on the still-focused editor deliberately: Done blurs it (commit),
 * Cancel writes the original value back and blurs (a no-op commit /
 * delete-if-empty).
 */

import { ChangeDetectionStrategy, Component, ElementRef, effect, inject } from '@angular/core';
import { Check, X } from 'lucide';
import { annotationKind, type TableAnnotation, type TextAnnotation } from '../../core/model';
import { SldI18n } from '../i18n/i18n.service';
import { buttonVariants } from '../shared/cn';
import { SldIconDirective } from '../shared/icon.component';
import { SldTooltip } from '../shared/tooltip';
import { injectEditorStore, select } from '../store/store-signal';

const GAP_PX = 8;
const TOP_FLIP_THRESHOLD_PX = 56;

const CELL_FO = '.ole-ann-cell-edit-fo';
const TEXT_FO = '.ole-free-annotation-edit-fo';

@Component({
  selector: 'sld-annotation-edit-toolbar',
  imports: [SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class:
      'ole-glass pointer-events-auto fixed left-0 top-0 z-40 hidden items-center gap-0.5 rounded-2xl border border-border p-1 shadow-md',
    role: 'toolbar',
    '[attr.aria-label]': "i18n.t('ctx.ariaEdit')",
  },
  template: `
    <ng-template #doneTip>
      <span class="font-medium">{{ i18n.t('ctx.done') }} · Enter</span>
    </ng-template>
    <button
      type="button"
      [class]="doneBtn"
      [sldTooltip]="doneTip"
      (mousedown)="$event.preventDefault()"
      (click)="done()"
      [attr.aria-label]="i18n.t('ctx.done')"
    >
      <svg [sldIcon]="Check"></svg>
    </button>
    <ng-template #cancelTip>
      <span class="font-medium">{{ i18n.t('ctx.cancel') }} · Esc</span>
    </ng-template>
    <button
      type="button"
      [class]="cancelBtn"
      [sldTooltip]="cancelTip"
      (mousedown)="$event.preventDefault()"
      (click)="cancel()"
      [attr.aria-label]="i18n.t('ctx.cancel')"
    >
      <svg [sldIcon]="X"></svg>
    </button>
  `,
})
export class SldAnnotationEditToolbar {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  private readonly el = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;
  protected readonly Check = Check;
  protected readonly X = X;
  protected readonly doneBtn = buttonVariants(
    'ghost',
    'icon',
    'size-7 text-emerald-600 hover:text-emerald-600 dark:text-emerald-400 dark:hover:text-emerald-400',
    ['h-9', 'w-9', 'hover:text-accent-foreground'],
  );
  protected readonly cancelBtn = buttonVariants('ghost', 'icon', 'size-7 text-muted-foreground', [
    'h-9',
    'w-9',
  ]);

  private readonly editing = select((s) => s.editingAnnotation);
  private readonly editingCell = select((s) => s.editingCell);

  constructor() {
    effect((onCleanup) => {
      const el = this.el;
      const editing = this.editing();
      this.editingCell();
      if (!editing) {
        el.style.display = 'none';
        return;
      }
      el.style.display = 'flex';

      let raf = 0;
      let last = '';
      const tick = () => {
        // Prefer the inner editor (input / contenteditable) — it hugs the
        // actual text, whereas the text foreignObject is an oversized 320px
        // growth box, which would push the buttons far to the right of short
        // notes.
        const scope = this.scope();
        const host =
          this.activeEditorEl() ??
          scope.querySelector(CELL_FO) ??
          scope.querySelector(TEXT_FO) ??
          scope.querySelector(`[data-annotation-id="${CSS.escape(editing)}"]`);
        if (host) {
          const r = host.getBoundingClientRect();
          // Anchor to the editor's top-left (where the text/cell actually
          // begins) so the buttons hug short content instead of trailing off
          // the right of the oversized text growth box.
          let ty = r.top - GAP_PX;
          let translateY = '-100%';
          if (ty < TOP_FLIP_THRESHOLD_PX) {
            ty = r.bottom + GAP_PX;
            translateY = '0%';
          }
          const transform = `translate3d(${r.left}px, ${ty}px, 0) translate(0, ${translateY})`;
          if (transform !== last) {
            el.style.transform = transform;
            last = transform;
          }
        }
        raf = requestAnimationFrame(tick);
      };
      raf = requestAnimationFrame(tick);
      onCleanup(() => cancelAnimationFrame(raf));
    });
  }

  private scope(): ParentNode {
    return this.el.closest('.ole-root') ?? document;
  }

  private activeEditorEl(): HTMLElement | null {
    const scope = this.scope();
    return (
      scope.querySelector<HTMLElement>(`${CELL_FO} input`) ??
      scope.querySelector<HTMLElement>(`${TEXT_FO} [contenteditable]`)
    );
  }

  protected done(): void {
    this.activeEditorEl()?.blur();
  }

  protected cancel(): void {
    const store = this.store.getState();
    const id = store.editingAnnotation;
    const ann = store.diagram.annotations?.find((a) => a.id === id);
    if (!ann) {
      store.setEditingAnnotation(null);
      return;
    }
    // Restore the pre-edit value into the DOM editor, then blur so the
    // editor's own commit path runs but sees "no change".
    const scope = this.scope();
    if (annotationKind(ann) === 'table' && store.editingCell) {
      const input = scope.querySelector<HTMLInputElement>(`${CELL_FO} input`);
      const [r, c] = store.editingCell;
      if (input) {
        input.value = (ann as TableAnnotation).cells[r]?.[c] ?? '';
        input.blur();
        return;
      }
    } else {
      const div = scope.querySelector<HTMLElement>(`${TEXT_FO} [contenteditable]`);
      if (div) {
        div.innerText = (ann as TextAnnotation).text ?? '';
        div.blur();
        return;
      }
    }
    store.setEditingAnnotation(null);
  }
}
