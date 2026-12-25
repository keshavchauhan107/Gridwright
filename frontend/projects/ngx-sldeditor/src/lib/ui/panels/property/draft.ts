/**
 * Commit-on-blur plumbing shared by the property rows (port of the React
 * original's `useDraft` hook in `PropertyPanel.tsx`).
 */

import {
  DestroyRef,
  Directive,
  ElementRef,
  effect,
  inject,
  input,
  linkedSignal,
  untracked,
  type Signal,
  type WritableSignal,
} from '@angular/core';

export interface Draft {
  /** What the field shows. */
  readonly text: WritableSignal<string>;
  set(next: string): void;
  /** Back to the stored value; the blur that usually follows is a no-op. */
  revert(): void;
  onFocus(): void;
  onBlur(): void;
}

/**
 * The uncommitted text of a field that commits on blur (TextRow, PinField,
 * NumberRow). A typed value must never be silently dropped, so besides blur
 * it is also committed when the field unmounts — the inspector remounts per
 * selected object (see `PropertyPanel`), and some ways of changing the
 * selection never blur the field (outline clicks, the assistant, a chrome
 * button that keeps focus where it is). The unmount commit goes through the
 * field's own latest `commit`, i.e. to the object it was editing.
 *
 * `set` writes the signal synchronously, so a blur dispatched in the same
 * tick as a keystroke or an Escape revert sees the current text, not the
 * previous render's.
 *
 * Must run in an injection context (it registers the unmount flush).
 */
export function createDraft(
  value: Signal<string>,
  commit: () => (text: string) => void,
): Draft {
  let focused = false;
  // The last text handed to `commit`: blur followed by unmount (or a commit
  // the store normalises back to the old value) must not commit it twice.
  let lastSent: string | null = null;

  // External change (undo/redo, the assistant): adopt it unless the user is
  // typing here — resetting mid-edit would clobber keystrokes.
  const text = linkedSignal<string, string>({
    source: value,
    computation: (v, prev) => {
      if (focused && prev) return prev.value;
      lastSent = null;
      return v;
    },
  });

  const flush = () => {
    const cur = untracked(text);
    if (cur === untracked(value) || cur === lastSent) return;
    lastSent = cur;
    untracked(commit)(cur);
  };

  inject(DestroyRef).onDestroy(flush);

  return {
    text,
    set: (next) => text.set(next),
    revert: () => text.set(untracked(value)),
    onFocus: () => {
      focused = true;
    },
    onBlur: () => {
      focused = false;
      flush();
    },
  };
}

/**
 * `[sldValue]="text"` — writes a form control's `value` only when it differs
 * from what the control already holds. A plain `[value]` binding would write
 * back the text the user just typed (moving nothing, but on a number input a
 * transient "1." reads back as "" and would wipe the field mid-typing — what
 * React's controlled number input special-cases).
 */
@Directive({ selector: '[sldValue]' })
export class SldValueDirective {
  readonly sldValue = input.required<string>();
  private readonly el = inject<ElementRef<HTMLInputElement | HTMLTextAreaElement>>(ElementRef)
    .nativeElement;

  constructor() {
    effect(() => {
      const v = this.sldValue();
      if (this.el.value !== v) this.el.value = v;
    });
  }
}
