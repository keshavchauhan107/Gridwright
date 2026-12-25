/**
 * Port of `NameEditor` from the React original's `canvas/AnnotationLayer.tsx`.
 *
 * In-place editor for an element's `name`. Mounted at the same anchor as
 * the structural label so the inline edit happens where the user expects
 * to see the name. Empty content clears the override (label falls back to
 * the element's ID); non-empty content sets `Element.name`.
 *
 * The editor is a touch larger than the label it stands in for (easier to hit
 * and read while typing) but never smaller — so a document with enlarged
 * labels edits at the size it renders at.
 *
 * Enter commits, Shift+Enter inserts a line break — the same keys as the
 * panel's Name field and a text annotation. A device tag is routinely stacked
 * ("QF1" over "630A/25kA"), but Enter-as-newline turned the "done" key most
 * people press into a stray empty line, and the edit then sat open until the
 * next click. Clicking anywhere else and ⌘/Ctrl+Enter also commit; Escape
 * cancels, as it does in the panel's fields and in text annotations.
 *
 * The typed text is also saved if the editor is destroyed without a blur (the
 * selection was cleared under it, another element went into edit) — a name
 * the user typed is never silently dropped. Only Escape discards.
 *
 * The host is the `<foreignObject class="ole-element-name-editor">` itself
 * (`keyboard-shortcuts.ts` blurs `.ole-element-name-editor div[contenteditable]`).
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  afterNextRender,
  computed,
  inject,
  input,
  signal,
  viewChild,
} from '@angular/core';
import { nameLines } from '../../../core/lib/element-labels';
import { injectEditorStore } from '../../store/store-signal';

const EDITOR_W = 200;
const EDITOR_FS = 9;

@Component({
  selector: 'foreignObject[sld-element-name-editor]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'ole-element-name-editor',
    '[attr.x]': 'x()',
    '[attr.y]': 'world()[1] - fs()',
    '[attr.width]': 'editorW',
    '[attr.height]': 'fs() * 1.3 * lineCount() + fs()',
  },
  template: `
    <div
      #box
      contenteditable="true"
      (blur)="commit()"
      (keydown)="onKeyDown($event)"
      (input)="onInput()"
      (pointerdown)="$event.stopPropagation()"
      (mousedown)="$event.stopPropagation()"
      style="pointer-events: auto; font-family: ui-sans-serif, system-ui, sans-serif; color: var(--foreground); background: var(--canvas-bg); outline: 1px dashed var(--selection); padding: 0 2px; display: inline-block; min-width: 20px; line-height: 1.1; white-space: pre-wrap; cursor: text"
      [style.font-size.px]="fs()"
      [style.text-align]="textAlign()"
    ></div>
  `,
})
export class SldElementNameEditor {
  readonly elementId = input.required<string>();
  readonly currentName = input.required<string>();
  readonly world = input.required<[number, number]>();
  readonly anchor = input.required<'start' | 'middle' | 'end'>();
  readonly fontSize = input.required<number>();

  private readonly store = injectEditorStore();
  private readonly box = viewChild.required<ElementRef<HTMLDivElement>>('box');

  protected readonly editorW = EDITOR_W;
  protected readonly fs = computed(() => Math.max(EDITOR_FS, this.fontSize()));
  // The foreignObject clips its content, so it has to grow with the text.
  // Tracked from the live content rather than sized once, or the second line
  // a user types would be typed into an invisible box.
  private readonly typedLines = signal<number | null>(null);
  protected readonly lineCount = computed(
    () => this.typedLines() ?? Math.max(1, this.currentName().split('\n').length),
  );
  // Position the foreignObject so the contentEditable's left edge matches
  // the requested SVG text-anchor — text-anchor is glyph-relative, but our
  // editor is a div without that semantic, so we translate by hand.
  protected readonly x = computed(() => {
    const a = this.anchor();
    let x = this.world()[0];
    if (a === 'middle') x -= EDITOR_W / 2;
    else if (a === 'end') x -= EDITOR_W;
    return x;
  });
  protected readonly textAlign = computed(() => {
    const a = this.anchor();
    return a === 'middle' ? 'center' : a === 'end' ? 'right' : 'left';
  });

  // Set once the edit is settled (saved or cancelled), so the blur that
  // follows a commit, or the destroy that follows either, does nothing more.
  private settled = false;
  // What has been typed, mirrored on every input: null until the first
  // keystroke, so opening and closing the editor without typing never
  // rewrites the name (not even to its normalised form).
  private typed: string | null = null;

  constructor() {
    afterNextRender(() => {
      const el = this.box().nativeElement;
      // Seeded once, imperatively: a text binding inside a contentEditable
      // would fight the user's typing.
      const name = this.currentName();
      el.textContent = name;
      el.focus();
      const range = document.createRange();
      range.selectNodeContents(el);
      const sel = window.getSelection();
      sel?.removeAllRanges();
      sel?.addRange(range);
    });
    // Destroyed without a blur: keep what was typed.
    inject(DestroyRef).onDestroy(() => this.save());
  }

  /** Write the typed text to the element; the editor stays as it is. */
  private save(): void {
    if (this.settled || this.typed === null) return;
    this.settled = true;
    const elementId = this.elementId();
    const store = this.store.getState();
    const el = store.diagram.elements.find((x) => x.id === elementId);
    if (!el) return;
    // Normalise through the same helper the label renderer uses, so what is
    // stored is exactly what will be drawn: per-line trim, blank lines
    // dropped (a stray trailing Enter is an accident, not a gap).
    const raw = this.typed.replace(/\u00a0/g, ' ');
    const text = nameLines(raw, '').join('\n');
    // Empty text clears the override; the structural label falls back to ID.
    const next = text === '' || text === elementId ? undefined : text;
    if (next !== el.name) store.updateElement(elementId, { name: next });
  }

  private close(): void {
    // Only close our own session: by the time a late blur arrives another
    // element may already be in edit.
    const store = this.store.getState();
    if (store.editingElement === this.elementId()) store.setEditingElement(null);
  }

  protected commit(): void {
    this.save();
    this.close();
  }

  protected onInput(): void {
    this.typed = this.box().nativeElement.innerText ?? '';
    this.typedLines.set(Math.max(1, this.typed.split('\n').length));
  }

  protected onKeyDown(e: KeyboardEvent): void {
    // Keep every key — Enter, Backspace, M, R… — away from the canvas
    // hotkeys behind the editor.
    e.stopPropagation();
    if (e.isComposing) return; // Enter picking an IME candidate
    if (e.key === 'Escape') {
      e.preventDefault();
      this.settled = true;
      this.close();
      return;
    }
    // Shift+Enter falls through to the contentEditable: a line break.
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      this.commit();
    }
  }
}
