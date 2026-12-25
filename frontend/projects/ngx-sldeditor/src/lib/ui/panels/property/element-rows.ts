/**
 * Element-specific rows of the property panel — ports of `KindFamilyRow`,
 * `PartnerRow`, `SizeRow`, `PinNumbersSection`, `StateField`,
 * `SchemaParamField`, `ParamField` and `ParamsSection` from the React
 * original's `PropertyPanel.tsx`.
 *
 * Commit handlers read the element from the store at commit time (the React
 * closures captured the last-rendered element — the same object, since a
 * render follows every store change).
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
  signal,
} from '@angular/core';
import { libraryById } from '../../../core/element-library';
import type { EditorState } from '../../../core/store';
import {
  isCircuitDiagram,
  SYMBOL_SCALE_MAX,
  SYMBOL_SCALE_MIN,
  type Element,
  type ElementId,
  type LibraryParamField,
  type LibraryStateField,
  type ParamValue,
} from '../../../core/model';
import { continuationKey, familyOf, isContinuation } from '../../../core/lib/kind-families';
import { centerOnWorld } from '../../../core/canvas/fit-to-content';
import { SldI18n } from '../../i18n/i18n.service';
import { injectEditorStore, select, shallowEqual } from '../../store/store-signal';
import { SldValueDirective } from './draft';
import {
  SldNumberRow,
  SldPinField,
  SldPropField,
  SldSegRow,
  SldTextRow,
  SldToggleButton,
} from './fields';

function findElement(s: EditorState, id: ElementId): Element | undefined {
  return s.diagram.elements.find((e) => e.id === id);
}

// ---------------------------------------------------------------------------
// KindFamilyRow
// ---------------------------------------------------------------------------

/**
 * Switch a contact between NO / NC / the four time-delay forms, or an
 * off-page connector between outgoing and incoming — in place, wires kept
 * (see `lib/kind-families.ts`). Renders nothing for kinds outside a family.
 */
@Component({
  selector: 'sld-prop-kind-family-row',
  imports: [SldSegRow, SldPropField],
  template: `
    @if (family(); as fam) {
      @if (fam.id === 'continuation') {
        <sld-prop-seg-row
          [label]="i18n.t('props.direction')"
          [value]="kind()"
          [options]="directionOptions()"
          (changed)="change($event)"
        />
      } @else {
        <sld-prop-field [label]="i18n.t('props.contactType')">
          <select
            [attr.aria-label]="i18n.t('props.contactType')"
            (change)="change($any($event.target).value)"
            class="h-7 w-full min-w-0 rounded-md border border-border/60 bg-transparent px-1.5 text-[11px]"
          >
            @for (k of fam.kinds; track k) {
              <option [value]="k" [selected]="k === kind()">{{ kindName(k) }}</option>
            }
          </select>
        </sld-prop-field>
      }
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldKindFamilyRow {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly elementId = input.required<ElementId>();
  readonly kind = input.required<string>();

  protected readonly family = computed(() => familyOf(this.kind()));
  protected readonly directionOptions = computed(() => [
    { value: 'continuation-out', label: this.i18n.t('props.directionOut') },
    { value: 'continuation-in', label: this.i18n.t('props.directionIn') },
  ]);

  protected kindName(k: string): string {
    return this.i18n.lib(`${k}.name`, libraryById[k]?.name ?? k);
  }

  protected change(next: string): void {
    this.store.getState().changeKind(this.elementId(), next);
  }
}

// ---------------------------------------------------------------------------
// PartnerRow
// ---------------------------------------------------------------------------

/**
 * Where an off-page connector's other end is. Same name = same conductor
 * (the compiler merges them), so this lists the other connectors sharing the
 * name and jumps to one on click. No partner is not an error — it may be on
 * another drawing — so the empty state is a plain note.
 */
@Component({
  selector: 'sld-prop-partner-row',
  imports: [SldPropField],
  template: `
    <sld-prop-field [label]="i18n.t('props.partner')">
      @if (!key()) {
        <span class="text-[11px] text-muted-foreground">{{ i18n.t('props.partnerUnnamed') }}</span>
      } @else if (partners().length === 0) {
        <span class="text-[11px] text-muted-foreground">{{ i18n.t('props.partnerNone') }}</span>
      } @else {
        <div class="flex flex-wrap gap-1">
          @for (pid of partners(); track pid) {
            <button
              type="button"
              (click)="jump(pid)"
              class="h-7 rounded-md border border-border/60 px-2 text-[11px] hover:bg-accent"
            >
              {{ i18n.t('props.partnerJump', { id: pid }) }}
            </button>
          }
        </div>
      }
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldPartnerRow {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly elementId = input.required<ElementId>();
  readonly name = input<string | undefined>(undefined);

  protected readonly key = computed(() => continuationKey(this.name()));
  // Select the array itself and derive below (the original's zustand note:
  // a selector that builds a new array every call never settles).
  private readonly elements = select((s) => s.diagram.elements);
  protected readonly partners = computed(
    () => {
      const key = this.key();
      const id = this.elementId();
      return key
        ? this.elements()
            .filter((e) => e.id !== id && isContinuation(e.kind) && continuationKey(e.name) === key)
            .map((e) => e.id)
        : [];
    },
    { equal: shallowEqual },
  );

  protected jump(pid: string): void {
    const st = this.store.getState();
    st.setSelection([pid]);
    const at = st.internal.layout.get(pid)?.at;
    if (at) centerOnWorld(at);
  }
}

// ---------------------------------------------------------------------------
// SizeRow
// ---------------------------------------------------------------------------

/**
 * Symbol size as a typed percentage — any value from 25% to 400%, the same
 * continuous range the corner grips on the canvas drag through (the grips are
 * the main way to resize; this is for an exact number). ↺ returns to 100%.
 * Commits on Enter or blur, one undo entry per commit.
 */
@Component({
  selector: 'sld-prop-size-row',
  imports: [SldPropField, SldValueDirective],
  template: `
    <sld-prop-field [label]="i18n.t('props.size')">
      <div class="flex items-center gap-1">
        <div class="relative min-w-0 flex-1">
          <input
            #box
            inputmode="decimal"
            [attr.aria-label]="i18n.t('props.size')"
            [sldValue]="draft() ?? pctText()"
            (input)="draft.set(box.value)"
            (blur)="commit()"
            (keydown)="onKey($event, box)"
            class="h-7 w-full rounded-md border border-border/60 bg-transparent pr-5 pl-2 font-mono text-[11px] tabular-nums outline-none focus:border-primary"
          />
          <span
            class="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 text-[11px] text-muted-foreground"
          >
            %
          </span>
        </div>
        @if (pct() !== 100) {
          <button
            type="button"
            [title]="i18n.t('props.sizeReset')"
            [attr.aria-label]="i18n.t('props.sizeReset')"
            (click)="set(100)"
            class="h-7 w-7 shrink-0 rounded-md text-[13px] leading-none text-muted-foreground hover:bg-accent"
          >
            ↺
          </button>
        }
      </div>
    </sld-prop-field>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldSizeRow {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly elementId = input.required<ElementId>();

  private readonly layout = select((s) => s.internal.layout);
  private readonly scale = computed(() => this.layout().get(this.elementId())?.scale ?? 1);
  protected readonly pct = computed(() => Math.round(this.scale() * 100));
  protected readonly pctText = computed(() => String(this.pct()));
  protected readonly draft = signal<string | null>(null);

  protected set(p: number): void {
    const v = Math.min(SYMBOL_SCALE_MAX, Math.max(SYMBOL_SCALE_MIN, p / 100));
    this.store.getState().updatePlacement(this.elementId(), { scale: Math.round(v * 100) / 100 });
  }

  protected commit(): void {
    const draft = this.draft();
    if (draft === null) return;
    const n = parseFloat(draft.replace(',', '.'));
    this.draft.set(null);
    if (Number.isFinite(n) && n > 0 && Math.round(n) !== this.pct()) this.set(n);
  }

  protected onKey(e: KeyboardEvent, box: HTMLInputElement): void {
    if (e.key === 'Enter') box.blur();
    if (e.key === 'Escape') this.draft.set(null);
  }
}

// ---------------------------------------------------------------------------
// PinNumbersSection
// ---------------------------------------------------------------------------

interface PinCell {
  id: string;
  value: string;
  placeholder: string;
  ariaLabel: string;
  tip: string | undefined;
  commit: (v: string) => void;
}

/**
 * "Pin numbers" — the designation printed beside each terminal on a circuit
 * diagram, editable per element (`Element.pinLabels`). The fields are laid out
 * the way the pins sit on the canvas — top pins in the first row, left to
 * right — so no terminal ids are needed to tell them apart.
 *
 * A field's placeholder is the library default; clearing a field returns to
 * it. "Hide" blanks every designation of the element (stored as `''`, which
 * `pinLabelOf` reads as hidden); a pin hidden that way shows "—".
 */
@Component({
  selector: 'sld-prop-pin-numbers',
  imports: [SldPinField],
  template: `
    @if (view(); as v) {
      <div class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
        <div class="flex items-center justify-between gap-2">
          <span class="text-[11px] text-muted-foreground">{{ i18n.t('props.pinNumbers') }}</span>
          <button
            type="button"
            (click)="toggleHidden()"
            [attr.aria-pressed]="v.allHidden"
            class="rounded px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-accent hover:text-foreground"
          >
            {{ v.allHidden ? i18n.t('props.pinNumbersShow') : i18n.t('props.pinNumbersHide') }}
          </button>
        </div>
        @if (!v.allHidden) {
            @for (row of v.rows; track row[0].id) {
              <div class="flex gap-1">
                @for (p of row; track p.id) {
                  <sld-prop-pin-field
                    [value]="p.value"
                    [placeholder]="p.placeholder"
                    [ariaLabel]="p.ariaLabel"
                    [tip]="p.tip"
                    [commit]="p.commit"
                  />
                }
              </div>
            }
        }
      </div>
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldPinNumbersSection {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly elementId = input.required<ElementId>();
  readonly element = input.required<Element>();

  private readonly circuit = select((s) => isCircuitDiagram(s.diagram));
  private readonly library = select((s) => s.internal.library);
  private readonly terminals = select((s) => s.internal.terminals);
  private readonly lib = computed(() => this.library().get(this.element().kind));

  protected readonly view = computed(() => {
    const lib = this.lib();
    if (!this.circuit() || !lib || lib.terminals.length === 0) return null;
    const id = this.elementId();
    const own = this.element().pinLabels ?? {};
    const allHidden = lib.terminals.every((lt) => own[lt.id] === '');
    const terminals = this.terminals();
    const pinsLabel = this.i18n.t('props.pinNumbers');

    // Rows by on-canvas height, then left to right.
    const placed = lib.terminals.map((lt, i) => {
      const w = terminals.get(`${id}.${lt.id}`)?.world ?? [lt.x, lt.y];
      return { lt, x: w[0], y: w[1], i };
    });
    placed.sort((a, b) => a.y - b.y || a.x - b.x || a.i - b.i);
    const rows: (typeof placed)[] = [];
    for (const p of placed) {
      const last = rows[rows.length - 1];
      if (last && Math.abs(last[0].y - p.y) < 1) last.push(p);
      else rows.push([p]);
    }

    return {
      allHidden,
      rows: rows.map((row) =>
        row.map(({ lt }): PinCell => ({
          id: lt.id,
          value: own[lt.id] ?? '',
          placeholder: own[lt.id] === '' ? '—' : (lt.label ?? ''),
          ariaLabel: `${pinsLabel} ${lt.label ?? lt.id}`,
          tip: lt.label,
          commit: (v) => this.commit(lt.id, v),
        })),
      ),
    };
  });

  private current() {
    const s = this.store.getState();
    const el = findElement(s, this.elementId()) ?? this.element();
    return { own: el.pinLabels ?? {}, lib: s.internal.library.get(el.kind) };
  }

  private write(next: Record<string, string>): void {
    this.store.getState().updateElement(this.elementId(), {
      pinLabels: Object.keys(next).length > 0 ? next : undefined,
    });
  }

  private commit(terminalId: string, raw: string): void {
    const { own, lib } = this.current();
    const v = raw.trim();
    const fallback = lib?.terminals.find((lt) => lt.id === terminalId)?.label ?? '';
    const next = { ...own };
    if (v === '' || v === fallback) delete next[terminalId];
    else next[terminalId] = v;
    this.write(next);
  }

  protected toggleHidden(): void {
    const { own, lib } = this.current();
    if (!lib) return;
    const allHidden = lib.terminals.every((lt) => own[lt.id] === '');
    const next: Record<string, string> = {};
    if (allHidden) {
      // Show again: drop the blanks, keep any real overrides.
      for (const [k, v] of Object.entries(own)) if (v !== '') next[k] = v;
    } else {
      for (const lt of lib.terminals) next[lt.id] = '';
    }
    this.write(next);
  }
}

// ---------------------------------------------------------------------------
// StateField
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-state-field',
  imports: [SldPropField, SldToggleButton, SldNumberRow, SldTextRow],
  template: `
    @switch (field().type) {
      @case ('boolean') {
        <sld-prop-field [label]="label()">
          <sld-prop-toggle [active]="!!cur()" (toggled)="onCommit(!cur())">
            {{ cur() ? i18n.t('common.yes') : i18n.t('common.no') }}
          </sld-prop-toggle>
        </sld-prop-field>
      }
      @case ('number') {
        <sld-prop-number-row [label]="label()" [value]="numValue()" [commit]="commitNumber" />
      }
      @default {
        <sld-prop-text-row [label]="label()" [value]="textValue()" [commit]="commitText" />
      }
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldStateField {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly elementId = input.required<ElementId>();
  readonly element = input.required<Element>();
  readonly field = input.required<LibraryStateField>();

  protected readonly label = computed(() => {
    const f = this.field();
    return this.i18n.lib(`${this.element().kind}.state.${f.name}`, f.label ?? f.name);
  });
  protected readonly cur = computed(
    () => this.element().state?.[this.field().name] ?? this.field().default,
  );
  protected readonly numValue = computed(() => {
    const c = this.cur();
    return typeof c === 'number' ? c : 0;
  });
  protected readonly textValue = computed(() => {
    const c = this.cur();
    return typeof c === 'string' ? c : '';
  });

  protected onCommit(next: ParamValue | undefined): void {
    const field = this.field();
    const el = findElement(this.store.getState(), this.elementId()) ?? this.element();
    const state = { ...(el.state ?? {}) };
    if (next === undefined || next === field.default) delete state[field.name];
    else state[field.name] = next;
    this.store.getState().updateElement(this.elementId(), {
      state: Object.keys(state).length > 0 ? state : undefined,
    });
  }

  protected readonly commitNumber = (v: number | undefined): void => this.onCommit(v);
  protected readonly commitText = (v: string): void =>
    this.onCommit(v.trim() === '' ? undefined : v);
}

// ---------------------------------------------------------------------------
// SchemaParamField / ParamField / ParamsSection
// ---------------------------------------------------------------------------

/**
 * What the checks assume when a number is left empty. Shown as the
 * placeholder, so an unset power factor reads "default 0.9" rather than a 0
 * that looks like a value (10-25 walkthrough).
 */
const IMPLIED_DEFAULTS: Record<string, number> = { cosphi: 0.9 };

/**
 * Schema-driven param row: uses the library entry's declared label / unit /
 * type / default.
 */
@Component({
  selector: 'sld-prop-schema-param',
  imports: [SldPropField, SldToggleButton, SldNumberRow, SldTextRow],
  template: `
    @switch (field().type) {
      @case ('boolean') {
        <sld-prop-field [label]="label()">
          <sld-prop-toggle [active]="!!cur()" (toggled)="onCommit(!cur())">
            {{ cur() ? i18n.t('common.yes') : i18n.t('common.no') }}
          </sld-prop-toggle>
        </sld-prop-field>
      }
      @case ('number') {
        <sld-prop-number-row
          [label]="label()"
          [value]="numValue()"
          [unit]="field().unit"
          [placeholder]="placeholder()"
          [hint]="hint()"
          [commit]="commitNumber"
        />
      }
      @default {
        <sld-prop-text-row
          [label]="label()"
          [value]="textValue()"
          [unit]="field().unit"
          [commit]="commitText"
        />
      }
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldSchemaParamField {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly elementId = input.required<ElementId>();
  readonly element = input.required<Element>();
  readonly field = input.required<LibraryParamField>();

  protected readonly cur = computed(
    () => this.element().params?.[this.field().name] ?? this.field().default,
  );
  protected readonly label = computed(() => {
    const f = this.field();
    return this.i18n.lib(`${this.element().kind}.param.${f.name}`, f.label ?? f.name);
  });
  protected readonly numValue = computed(() => {
    const c = this.cur();
    return typeof c === 'number' ? c : undefined;
  });
  protected readonly textValue = computed(() => {
    const c = this.cur();
    return typeof c === 'string' ? c : '';
  });
  protected readonly placeholder = computed(() => {
    const implied = IMPLIED_DEFAULTS[this.field().name];
    return implied !== undefined ? this.i18n.t('props.defaultHint', { v: implied }) : undefined;
  });
  // The generic load's P is in MW while motors, sockets and lights are
  // in kW (10-25 walkthrough): spell the MW value out in kW.
  protected readonly hint = computed(() => {
    const cur = this.cur();
    return this.field().unit === 'MW' && typeof cur === 'number' && cur > 0
      ? `= ${(cur * 1000).toLocaleString(undefined, { maximumFractionDigits: 3 })} kW`
      : undefined;
  });

  protected onCommit(next: ParamValue | undefined): void {
    const field = this.field();
    const el = findElement(this.store.getState(), this.elementId()) ?? this.element();
    const params = { ...(el.params ?? {}) };
    // Only an empty value drops the key. A value that merely *equals* the
    // library default is still an explicit choice and has to persist: canvas
    // labels render from `element.params` without consulting defaults, so
    // discarding it made the most common ratings unlabelable — an RCD left at
    // its default 30 mA could never display "30mA", which is exactly the text
    // users were typing by hand as floating annotations. It also made the two
    // authoring paths disagree, since the AI writing `IDn: 30` through
    // apply_ops did produce a label.
    if (next === undefined || next === '') delete params[field.name];
    else params[field.name] = next;
    this.store.getState().updateElement(this.elementId(), {
      params: Object.keys(params).length > 0 ? params : undefined,
    });
  }

  protected readonly commitNumber = (v: number | undefined): void => this.onCommit(v);
  protected readonly commitText = (v: string): void =>
    this.onCommit(v.trim() === '' ? undefined : v);
}

/**
 * Param row driven purely by the stored value's type (no library schema
 * required). Number/boolean/string are each rendered with the right input;
 * empty strings clear the key so users don't leave dangling `""` values.
 */
@Component({
  selector: 'sld-prop-param',
  imports: [SldPropField, SldToggleButton, SldNumberRow, SldTextRow],
  template: `
    @switch (valueType()) {
      @case ('boolean') {
        <sld-prop-field [label]="fieldKey()">
          <sld-prop-toggle [active]="value() === true" (toggled)="onCommit(!value())">
            {{ value() ? i18n.t('common.yes') : i18n.t('common.no') }}
          </sld-prop-toggle>
        </sld-prop-field>
      }
      @case ('number') {
        <sld-prop-number-row [label]="fieldKey()" [value]="numValue()" [commit]="commitNumber" />
      }
      @default {
        <sld-prop-text-row [label]="fieldKey()" [value]="textValue()" [commit]="commitText" />
      }
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldParamField {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly elementId = input.required<ElementId>();
  readonly element = input.required<Element>();
  readonly fieldKey = input.required<string>();
  readonly value = input.required<ParamValue>();

  protected readonly valueType = computed(() => typeof this.value());
  protected readonly numValue = computed(() => this.value() as number);
  protected readonly textValue = computed(() => this.value() as string);

  protected onCommit(next: ParamValue | undefined): void {
    const key = this.fieldKey();
    const el = findElement(this.store.getState(), this.elementId()) ?? this.element();
    const params = { ...(el.params ?? {}) };
    if (next === undefined) delete params[key];
    else params[key] = next;
    this.store.getState().updateElement(this.elementId(), {
      params: Object.keys(params).length > 0 ? params : undefined,
    });
  }

  protected readonly commitNumber = (v: number | undefined): void => this.onCommit(v);
  protected readonly commitText = (v: string): void =>
    this.onCommit(v.trim() === '' ? undefined : v);
}

@Component({
  selector: 'sld-prop-params-section',
  imports: [SldSchemaParamField, SldParamField],
  template: `
    @if (schema().length > 0 || extras().length > 0) {
      <div class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
        @for (field of schema(); track field.name) {
          <sld-prop-schema-param [elementId]="elementId()" [element]="element()" [field]="field" />
        }
        @for (x of extras(); track x[0]) {
          <sld-prop-param
            [elementId]="elementId()"
            [element]="element()"
            [fieldKey]="x[0]"
            [value]="x[1]"
          />
        }
      </div>
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldParamsSection {
  readonly elementId = input.required<ElementId>();
  readonly element = input.required<Element>();
  readonly schema = input.required<readonly LibraryParamField[]>();

  protected readonly extras = computed(() => {
    const schemaKeys = new Set(this.schema().map((p) => p.name));
    const params = this.element().params;
    return params ? Object.entries(params).filter(([k]) => !schemaKeys.has(k)) : [];
  });
}
