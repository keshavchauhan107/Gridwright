/**
 * Form bits of the property panel — ports of `Field`, `TextRow`,
 * `TextAreaRow`, `NumberRow`, `ToggleButton`, `SegRow`, `ColorRow`,
 * `StrokeGlyph`, `StepperRow`, `FontSizeRow` and `PinField` from the React
 * original's `PropertyPanel.tsx`, with the original's markup and Tailwind
 * classes (the sheet inspector reuses `Field`, `SegRow` and `TextRow`, hence
 * the exports).
 *
 * Wrapper components carry `display: contents` on their host (`contents`),
 * so the DOM boxes are the original's: a row's `<div class="flex …">` is the
 * flex item of the panel column, a pin field's `<input>` is the flex item of
 * its row.
 *
 * Commit callbacks are passed as function *inputs* (`[commit]`), not outputs:
 * a field commits what it holds when it is destroyed (see `createDraft`), and
 * an Angular output is already torn down by then.
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  inject,
  input,
  linkedSignal,
  output,
  untracked,
} from '@angular/core';
import type { LocaleKey } from '../../../core/i18n';
import type { DiagramColor } from '../../../core/model';
import { COLOR_ORDER, inkClass } from '../../../core/lib/colors';
import { SldI18n } from '../../i18n/i18n.service';
import { cn } from '../../shared/cn';
import { SldValueDirective, createDraft } from './draft';

const isComposing = (e: KeyboardEvent) => e.isComposing;

/** Input classes shared by TextRow / TextAreaRow / NumberRow. */
const TEXT_INPUT =
  'w-full rounded-md border border-border/60 bg-background/50 px-2 text-[11px] focus:border-border focus:outline-none focus:ring-1 focus:ring-ring';

// ---------------------------------------------------------------------------
// Field — label + control.
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-field',
  template: `
    <!-- Wraps rather than truncates: "Active po…" told the user nothing. -->
    <label
      [title]="label()"
      class="w-16 shrink-0 break-words text-[11px] leading-tight text-muted-foreground"
      >{{ label() }}</label
    >
    <div class="min-w-0 flex-1"><ng-content /></div>
  `,
  host: { class: 'flex items-center gap-2' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldPropField {
  readonly label = input.required<string>();
}

// ---------------------------------------------------------------------------
// TextRow
// ---------------------------------------------------------------------------

/** Rows a `multiline` TextRow will grow to before it starts scrolling. */
const TEXT_ROW_MAX_ROWS = 6;

@Component({
  selector: 'sld-prop-text-row',
  imports: [SldPropField, SldValueDirective],
  template: `
    <sld-prop-field [label]="label()">
      <div class="relative">
        @if (multiline()) {
          <textarea
            #box
            [class]="cls()"
            [rows]="rows()"
            [sldValue]="draft.text()"
            [attr.placeholder]="placeholder() ?? null"
            [attr.aria-label]="label()"
            (input)="draft.set(box.value)"
            (focus)="draft.onFocus()"
            (blur)="draft.onBlur()"
            (keydown)="onAreaKey($event, box)"
          ></textarea>
        } @else {
          <input
            #box
            type="text"
            [class]="cls()"
            [sldValue]="draft.text()"
            [attr.placeholder]="placeholder() ?? null"
            [attr.aria-label]="label()"
            (input)="draft.set(box.value)"
            (focus)="draft.onFocus()"
            (blur)="draft.onBlur()"
            (keydown)="onKey($event, box)"
          />
        }
        @if (unit()) {
          <span
            class="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-muted-foreground"
            >{{ unit() }}</span
          >
        }
      </div>
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldTextRow {
  readonly label = input.required<string>();
  readonly value = input.required<string>();
  readonly placeholder = input<string | undefined>(undefined);
  readonly unit = input<string | undefined>(undefined);
  /**
   * The value may hold line breaks and the box grows with the content.
   * Enter still commits — it is a name, and "type it, press Enter" is what
   * everyone does; with Enter as a newline, most users' first Enter became
   * a stray line break in the name instead of "done". A deliberate line
   * break is Shift+Enter, the same as in a text annotation on the canvas.
   * ⌘/Ctrl+Enter also commits; Escape reverts.
   */
  readonly multiline = input(false);
  readonly commit = input.required<(v: string) => void>();

  readonly draft = createDraft(this.value, () => this.commit());
  readonly rows = computed(() =>
    Math.min(TEXT_ROW_MAX_ROWS, Math.max(1, this.draft.text().split('\n').length)),
  );
  protected readonly cls = computed(() =>
    cn(TEXT_INPUT, this.unit() && 'pr-8', this.multiline() ? 'resize-none py-1.5 leading-snug' : 'h-7'),
  );

  onKey(e: KeyboardEvent, box: HTMLInputElement): void {
    if (isComposing(e)) return;
    if (e.key === 'Enter') box.blur();
    if (e.key === 'Escape') {
      this.draft.revert();
      box.blur();
    }
  }

  onAreaKey(e: KeyboardEvent, box: HTMLTextAreaElement): void {
    // Shift+Enter falls through to the textarea: a line break.
    if (e.key === 'Enter' && !e.shiftKey && !isComposing(e)) {
      e.preventDefault();
      box.blur();
    }
    if (e.key === 'Escape') {
      this.draft.revert();
      box.blur();
    }
    // Everything else belongs to the box — but must not reach the
    // canvas hotkeys behind it.
    e.stopPropagation();
  }
}

// ---------------------------------------------------------------------------
// TextAreaRow — notes.
// ---------------------------------------------------------------------------

/** How long after the last keystroke a note auto-saves. */
const NOTE_AUTOSAVE_MS = 350;

/**
 * Multi-line text row that **auto-saves while typing** (debounced) and
 * flushes on blur/unmount. Notes used to persist on blur only, which read
 * as data loss: type a note, press Enter (newline — documented behavior),
 * see no confirmation, click elsewhere → "my note disappeared". Auto-saving
 * also covers the panel unmounting while occluded, where blur never fires.
 *
 * Call sites must re-create the row per edited entity (the inspectors are
 * keyed by id) so a pending debounce can never flush into a different
 * element after a selection change (the unmount flush commits through the
 * old row's own `commit`).
 */
@Component({
  selector: 'sld-prop-textarea-row',
  imports: [SldPropField, SldValueDirective],
  template: `
    <sld-prop-field [label]="label()">
      <textarea
        #box
        rows="2"
        class="w-full resize-none rounded-md border border-border/60 bg-background/50 px-2 py-1 text-[11px] focus:border-border focus:outline-none focus:ring-1 focus:ring-ring"
        [sldValue]="local()"
        [attr.aria-label]="label()"
        (focus)="focused = true"
        (input)="onInput(box.value)"
        (blur)="onBlur()"
      ></textarea>
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldTextAreaRow {
  readonly label = input.required<string>();
  readonly value = input.required<string>();
  readonly commit = input.required<(v: string) => void>();

  protected focused = false;
  private timer: ReturnType<typeof setTimeout> | null = null;
  // Never re-commit what was already sent (commits trim, so the store value
  // can legitimately differ from `local` while typing trailing whitespace).
  private lastSent: string | null = null;

  // External change (undo/redo, AI edit): adopt it unless the user is
  // actively typing here — resetting mid-edit would clobber keystrokes.
  protected readonly local = linkedSignal<string, string>({
    source: this.value,
    computation: (v, prev) => {
      if (this.focused && prev) return prev.value;
      this.lastSent = null;
      return v;
    },
  });

  constructor() {
    // Flush on unmount so nothing is lost when the panel closes while the
    // textarea still holds uncommitted text.
    inject(DestroyRef).onDestroy(() => this.flush());
  }

  protected onInput(v: string): void {
    this.local.set(v);
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.timer = null;
      this.flush();
    }, NOTE_AUTOSAVE_MS);
  }

  protected onBlur(): void {
    this.focused = false;
    this.flush();
  }

  private flush(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    const cur = untracked(this.local);
    if (cur === untracked(this.value) || cur === this.lastSent) return;
    this.lastSent = cur;
    untracked(this.commit)(cur);
  }
}

// ---------------------------------------------------------------------------
// NumberRow
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-number-row',
  imports: [SldPropField, SldValueDirective],
  template: `
    <sld-prop-field [label]="label()">
      <div class="relative">
        <input
          #box
          type="number"
          [class]="cls()"
          [sldValue]="draft.text()"
          [attr.placeholder]="placeholder() ?? null"
          [attr.min]="min() ?? null"
          [attr.aria-label]="label()"
          (input)="draft.set(box.value)"
          (focus)="draft.onFocus()"
          (blur)="draft.onBlur()"
          (keydown)="onKey($event, box)"
        />
        @if (unit()) {
          <span
            class="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-[10px] text-muted-foreground"
            >{{ unit() }}</span
          >
        }
      </div>
      @if (hint()) {
        <div class="mt-0.5 text-[10px] text-muted-foreground">{{ hint() }}</div>
      }
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldNumberRow {
  readonly label = input.required<string>();
  /** Undefined = not set: the field shows empty (with `placeholder`), not 0. */
  readonly value = input<number | undefined>(undefined);
  readonly min = input<number | undefined>(undefined);
  readonly unit = input<string | undefined>(undefined);
  readonly placeholder = input<string | undefined>(undefined);
  /** A quiet line under the input, e.g. the value converted to kW. */
  readonly hint = input<string | undefined>(undefined);
  /** Called with undefined when the user clears a field that had a value. */
  readonly commit = input.required<(v: number | undefined) => void>();

  protected readonly cls = computed(() =>
    cn(
      'h-7 w-full rounded-md border border-border/60 bg-background/50 px-2 font-mono text-[11px] tabular-nums placeholder:font-sans placeholder:text-muted-foreground/70 focus:border-border focus:outline-none focus:ring-1 focus:ring-ring',
      this.unit() && 'pr-8',
    ),
  );

  private readonly shown = computed(() => {
    const v = this.value();
    return v === undefined ? '' : String(v);
  });

  readonly draft = createDraft(this.shown, () => (text: string) => {
    const value = untracked(this.value);
    const commit = untracked(this.commit);
    if (text.trim() === '') {
      if (value !== undefined) commit(undefined);
      return;
    }
    const n = Number(text);
    if (Number.isFinite(n) && n !== value) commit(n);
    else this.draft.revert();
  });

  onKey(e: KeyboardEvent, box: HTMLInputElement): void {
    if (isComposing(e)) return;
    if (e.key === 'Enter') box.blur();
    if (e.key === 'Escape') {
      this.draft.revert();
      box.blur();
    }
  }
}

// ---------------------------------------------------------------------------
// ToggleButton
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-toggle',
  template: `
    <button type="button" [class]="cls()" [attr.aria-pressed]="active()" (click)="toggled.emit()">
      <ng-content />
    </button>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldToggleButton {
  readonly active = input.required<boolean>();
  readonly toggled = output<void>();

  protected readonly cls = computed(() =>
    cn(
      'flex h-6 w-full items-center justify-center gap-1.5 rounded border text-[10px] transition-colors',
      this.active()
        ? 'border-[var(--selection)] bg-[var(--selection)]/15 text-foreground'
        : 'border-border/60 text-muted-foreground hover:bg-accent',
    ),
  );
}

// ---------------------------------------------------------------------------
// SegRow — segmented single-choice control (2–3 options).
// ---------------------------------------------------------------------------

/**
 * A stroke option drawn rather than named.
 *
 * "Thin / Medium / Thick" and "Solid / Dashed / Dotted" do not fit three-across
 * in a 224px panel in English, and would not fit in German or Russian either —
 * but a weight is a thing you can simply show, which is what every drawing tool
 * does. The word survives as the accessible name and the tooltip.
 */
export interface StrokeGlyph {
  width: number;
  dash?: string;
}

export interface SegOption<T extends string = string> {
  value: T;
  label: string;
  /** Stroke glyph (`StrokeGlyph`). */
  glyph?: StrokeGlyph;
  /** Sheet orientation glyph (the sheet inspector's `PaperGlyph`). */
  paper?: 'landscape' | 'portrait';
}

@Component({
  selector: 'sld-prop-seg-row',
  imports: [SldPropField],
  template: `
    <sld-prop-field [label]="label()">
      <div class="flex overflow-hidden rounded-md border border-border/60">
        @for (o of options(); track o.value) {
          <button
            type="button"
            [attr.aria-pressed]="value() === o.value"
            [attr.aria-label]="o.label"
            [title]="o.label"
            [class]="btnClass(o)"
            (click)="changed.emit(o.value)"
          >
            @if (o.glyph; as g) {
              <svg viewBox="0 0 28 12" class="h-3 w-7" aria-hidden="true">
                <svg:line
                  x1="2"
                  y1="6"
                  x2="26"
                  y2="6"
                  stroke="currentColor"
                  [attr.stroke-width]="g.width"
                  [attr.stroke-dasharray]="g.dash ?? null"
                  stroke-linecap="round"
                />
              </svg>
            } @else if (o.paper) {
              <!-- Orientation drawn rather than named, like the stroke glyphs:
                   two words side by side do not fit the panel in every language. -->
              <svg viewBox="0 0 16 16" class="size-4" aria-hidden="true">
                @if (o.paper === 'landscape') {
                  <svg:rect x="1.5" y="4" width="13" height="8" rx="1" fill="none" stroke="currentColor" stroke-width="1.3" />
                } @else {
                  <svg:rect x="4" y="1.5" width="8" height="13" rx="1" fill="none" stroke="currentColor" stroke-width="1.3" />
                }
              </svg>
            } @else {
              {{ o.label }}
            }
          </button>
        }
      </div>
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldSegRow {
  readonly label = input.required<string>();
  readonly value = input.required<string>();
  readonly options = input.required<readonly SegOption[]>();
  readonly changed = output<string>();

  protected btnClass(o: SegOption): string {
    return cn(
      'h-7 flex-1 truncate px-1.5 text-[11px] transition-colors',
      (o.glyph || o.paper) && 'flex items-center justify-center',
      this.value() === o.value
        ? 'bg-primary text-primary-foreground'
        : 'text-muted-foreground hover:bg-accent hover:text-accent-foreground',
    );
  }
}

// ---------------------------------------------------------------------------
// ColorRow
// ---------------------------------------------------------------------------

/**
 * Six swatches — the whole palette, always visible.
 *
 * A row of swatches rather than a dropdown because colour is a glanceable
 * property: the user is looking at the drawing, not reading a list, and one
 * click has to be enough. `default` shows as the theme's own ink so "back to
 * normal" is a swatch like any other rather than a hidden reset.
 */
@Component({
  selector: 'sld-prop-color-row',
  imports: [SldPropField],
  template: `
    <sld-prop-field [label]="label()">
      <div class="flex gap-1">
        @for (c of colors; track c) {
          <button
            type="button"
            [attr.aria-pressed]="current() === c"
            [attr.aria-label]="colorName(c)"
            [title]="colorName(c)"
            [class]="btnClass(c)"
            (click)="changed.emit(c)"
          >
            <span
              [class]="fillClass(c)"
              [style.background-color]="c === 'default' ? 'var(--foreground)' : 'currentColor'"
            ></span>
          </button>
        }
      </div>
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldColorRow {
  private readonly i18n = inject(SldI18n);
  readonly label = input.required<string>();
  readonly value = input<DiagramColor | undefined>(undefined);
  readonly changed = output<DiagramColor>();

  protected readonly colors = COLOR_ORDER;
  protected readonly current = computed(() => this.value() ?? 'default');
  protected btnClass(c: DiagramColor): string {
    return cn(
      'size-6 rounded-md border transition-shadow',
      this.current() === c ? 'border-primary ring-1 ring-primary' : 'border-border/60 hover:border-border',
    );
  }
  protected fillClass(c: DiagramColor): string {
    return cn('block size-full rounded-[3px]', inkClass(c));
  }
  protected colorName(c: DiagramColor): string {
    return this.i18n.t(`props.color.${c}` as LocaleKey);
  }
}

// ---------------------------------------------------------------------------
// StepperRow — integer stepper with − / + buttons (rows/cols count).
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-stepper-row',
  imports: [SldPropField],
  template: `
    <sld-prop-field [label]="label()">
      <div class="flex items-center gap-1">
        <button
          type="button"
          [attr.aria-label]="label() + ' −'"
          [disabled]="value() <= min()"
          (click)="changed.emit(value() - 1)"
          class="h-7 w-7 rounded-md border border-border/60 text-[13px] leading-none text-muted-foreground hover:bg-accent disabled:pointer-events-none disabled:opacity-40"
        >
          −
        </button>
        <span class="w-8 text-center font-mono text-[11px] tabular-nums">{{ value() }}</span>
        <button
          type="button"
          [attr.aria-label]="label() + ' +'"
          (click)="changed.emit(value() + 1)"
          class="h-7 w-7 rounded-md border border-border/60 text-[13px] leading-none text-muted-foreground hover:bg-accent"
        >
          +
        </button>
      </div>
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldStepperRow {
  readonly label = input.required<string>();
  readonly value = input.required<number>();
  readonly min = input.required<number>();
  readonly changed = output<number>();
}

// ---------------------------------------------------------------------------
// FontSizeRow — numeric font-size input; empty commits back to the default.
// ---------------------------------------------------------------------------

const FONT_SIZE_MIN = 5;
const FONT_SIZE_MAX = 32;
const FONT_SIZE_DEFAULT = 8;

@Component({
  selector: 'sld-prop-font-size-row',
  imports: [SldTextRow],
  template: `
    <sld-prop-text-row
      [label]="label()"
      [value]="text()"
      [placeholder]="defaultText"
      unit="px"
      [commit]="onText"
    />
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldFontSizeRow {
  readonly label = input.required<string>();
  readonly value = input<number | undefined>(undefined);
  readonly commit = input.required<(v: number | undefined) => void>();

  protected readonly defaultText = String(FONT_SIZE_DEFAULT);
  protected readonly text = computed(() => {
    const v = this.value();
    return v != null ? String(v) : '';
  });
  protected readonly onText = (v: string): void => {
    const trimmed = v.trim();
    if (trimmed === '') {
      this.commit()(undefined);
      return;
    }
    const n = Number(trimmed);
    if (!Number.isFinite(n)) return;
    this.commit()(Math.min(FONT_SIZE_MAX, Math.max(FONT_SIZE_MIN, Math.round(n))));
  };
}

// ---------------------------------------------------------------------------
// PinField — one terminal designation.
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-pin-field',
  imports: [SldValueDirective],
  template: `
    <input
      #box
      type="text"
      class="h-7 w-0 min-w-0 flex-1 rounded-md border border-border/60 bg-background/50 px-1 text-center font-mono text-[11px] placeholder:text-muted-foreground/60 focus:border-border focus:outline-none focus:ring-1 focus:ring-ring"
      [sldValue]="draft.text()"
      [attr.placeholder]="placeholder()"
      [attr.aria-label]="ariaLabel()"
      [attr.title]="tip() ?? null"
      (input)="draft.set(box.value)"
      (focus)="draft.onFocus()"
      (blur)="draft.onBlur()"
      (keydown)="onKey($event, box)"
    />
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldPinField {
  readonly value = input.required<string>();
  readonly placeholder = input.required<string>();
  readonly ariaLabel = input.required<string>();
  /** The library default, so a filled-in field still says what it replaced. */
  readonly tip = input<string | undefined>(undefined);
  readonly commit = input.required<(v: string) => void>();

  readonly draft = createDraft(this.value, () => this.commit());

  onKey(e: KeyboardEvent, box: HTMLInputElement): void {
    if (isComposing(e)) return;
    if (e.key === 'Enter') box.blur();
    if (e.key === 'Escape') {
      this.draft.revert();
      box.blur();
    }
  }
}
