/**
 * Circuit diagrams: conductor presets (ports of `ConductorRow`,
 * `ConductorChip` and `RailConductorRow` from the React original's
 * `PropertyPanel.tsx`).
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
} from '@angular/core';
import type { LocaleKey } from '../../../core/i18n';
import { isCircuitDiagram, type Bus, type DiagramColor } from '../../../core/model';
import { inkClass } from '../../../core/lib/colors';
import {
  applyConductor,
  applyRailPreset,
  CONDUCTOR_PRESETS,
  longestWire,
  nodeHasConductor,
  RAIL_PRESETS,
  railHasPreset,
  wireHasConductor,
  type RailPreset,
} from '../../../core/lib/conductors';
import { SldI18n } from '../../i18n/i18n.service';
import { injectEditorStore, select } from '../../store/store-signal';
import { cn } from '../../shared/cn';

/** The colour name each conductor colour is announced by (tooltip). */
const CONDUCTOR_COLOR_KEY: Partial<Record<DiagramColor, LocaleKey>> = {
  brown: 'props.conductor.L1',
  default: 'props.conductor.L2',
  gray: 'props.conductor.L3',
  blue: 'props.conductor.N',
  'green-yellow': 'props.conductor.PE',
};

interface ChipView {
  preset: RailPreset;
  active: boolean;
  tip: string;
  btnClass: string;
  dotClass: string;
  dotBg: string | null;
}

function chipView(i18n: SldI18n, preset: RailPreset, active: boolean): ChipView {
  const colorKey = CONDUCTOR_COLOR_KEY[preset.color];
  const tip = colorKey ? `${preset.label} · ${i18n.t(colorKey)}` : preset.label;
  const pe = preset.color === 'green-yellow';
  return {
    preset,
    active,
    tip,
    btnClass: cn(
      'flex h-7 flex-1 items-center justify-center gap-1 border-border/60 font-mono text-[11px] transition-colors [&:not(:first-child)]:border-l',
      active
        ? 'bg-accent font-semibold text-foreground'
        : 'text-muted-foreground hover:bg-accent hover:text-accent-foreground',
    ),
    dotClass: cn(
      'size-2 shrink-0 rounded-full',
      pe ? 'ole-pe-swatch' : cn('bg-current', inkClass(preset.color)),
    ),
    dotBg: preset.color === 'default' ? 'var(--foreground)' : null,
  };
}

/** One segment of a conductor row: colour dot + designation. */
const CHIP_TEMPLATE = `
  <button
    type="button"
    [attr.aria-pressed]="c.active"
    [attr.aria-label]="c.tip"
    [title]="c.tip"
    [class]="c.btnClass"
    (click)="apply(c.preset)"
  >
    <span aria-hidden="true" [class]="c.dotClass" [style.background-color]="c.dotBg"></span>
    {{ c.preset.label }}
  </button>
`;

/**
 * "Conductor" — five chips, L1 L2 L3 N PE, each setting the IEC 60445 colour
 * AND the designation of the wire(s) in one undo step (see `lib/conductors`).
 * Circuit diagrams only: a single-line diagram's one line is all phases.
 * For a whole node (`node`), the label goes on its longest wire only.
 */
@Component({
  selector: 'sld-prop-conductor-row',
  template: `
    @if (chips(); as list) {
      <div class="flex flex-col gap-1">
        <span class="text-[11px] text-muted-foreground">{{ i18n.t('props.conductor') }}</span>
        <div
          role="group"
          [attr.aria-label]="i18n.t('props.conductor')"
          class="flex overflow-hidden rounded-md border border-border/60"
        >
          @for (c of list; track c.preset.label) {
            ${CHIP_TEMPLATE}
          }
        </div>
      </div>
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldConductorRow {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly wireIds = input.required<readonly string[]>();
  readonly node = input(false);

  private readonly circuit = select((s) => isCircuitDiagram(s.diagram));
  private readonly wires = select((s) => s.diagram.wires);
  private readonly renders = select((s) => s.internal.wireRenders);
  private readonly labelOn = computed(() =>
    this.node() ? longestWire(this.wireIds(), this.renders()) : undefined,
  );

  protected readonly chips = computed<ChipView[] | null>(() => {
    const wireIds = this.wireIds();
    if (!this.circuit() || wireIds.length === 0) return null;
    const ids = new Set(wireIds);
    const picked = (this.wires() ?? []).filter((w) => ids.has(w.id));
    const labelOn = this.labelOn();
    const node = this.node();
    return CONDUCTOR_PRESETS.map((p) =>
      chipView(
        this.i18n,
        p,
        node
          ? nodeHasConductor(picked, p, labelOn)
          : picked.length > 0 && picked.every((w) => wireHasConductor(w, p)),
      ),
    );
  });

  protected apply(p: RailPreset): void {
    const wireIds = [...this.wireIds()];
    const labelOn = this.labelOn();
    const preset = CONDUCTOR_PRESETS.find((c) => c.label === p.label)!;
    this.store.getState().dispatch((d) => applyConductor(d, wireIds, preset, labelOn));
  }
}

/**
 * "Conductor" for a supply rail: one click names AND colours it. Two rows —
 * the main-circuit conductors (L1 L2 L3 N PE, as on a wire) and the control
 * potentials (L +24V 0V) — because eight chips do not fit one row of the
 * panel.
 */
@Component({
  selector: 'sld-prop-rail-conductor-row',
  template: `
    <div class="flex flex-col gap-1">
      <span class="text-[11px] text-muted-foreground">{{ i18n.t('props.conductor') }}</span>
      @for (row of rows(); track $index) {
        <div
          role="group"
          [attr.aria-label]="i18n.t('props.conductor')"
          class="flex overflow-hidden rounded-md border border-border/60"
        >
          @for (c of row; track c.preset.label) {
            ${CHIP_TEMPLATE}
          }
        </div>
      }
    </div>
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldRailConductorRow {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly bus = input.required<Bus>();

  protected readonly rows = computed(() => {
    const bus = this.bus();
    const all = RAIL_PRESETS.map((p) => chipView(this.i18n, p, railHasPreset(bus, p)));
    return [all.slice(0, CONDUCTOR_PRESETS.length), all.slice(CONDUCTOR_PRESETS.length)];
  });

  protected apply(p: RailPreset): void {
    const busId = this.bus().id;
    this.store.getState().dispatch((d) => applyRailPreset(d, busId, p));
  }
}
