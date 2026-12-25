/**
 * Bus and junction inspectors — ports of `BusInspector`, `BusParams`,
 * `updateBusEntry` and `JunctionPanel` from the React original's
 * `PropertyPanel.tsx`. Both are re-created per selected id by the parent.
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
} from '@angular/core';
import type { StoreApi } from 'zustand/vanilla';
import type { EditorState } from '../../../core/store';
import {
  isCircuitDiagram,
  type Bus,
  type BusId,
  type DiagramColor,
  type Junction,
  type ParamValue,
} from '../../../core/model';
import { SldI18n } from '../../i18n/i18n.service';
import { injectEditorStore, select } from '../../store/store-signal';
import { SldRailConductorRow } from './conductor-rows';
import { SldColorRow, SldNumberRow, SldTextAreaRow, SldTextRow } from './fields';

function updateBusEntry(store: StoreApi<EditorState>, id: BusId, patch: Partial<Bus>): void {
  store.getState().dispatch((d) => {
    const buses = (d.buses ?? []).map((b) => (b.id === id ? { ...b, ...patch } : b));
    return { ...d, buses };
  });
}

// ---------------------------------------------------------------------------
// Bus inspector — selected bus shows name + Un + span (read-only span).
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-bus',
  imports: [SldRailConductorRow, SldTextRow, SldTextAreaRow, SldColorRow, SldNumberRow],
  template: `
      @if (circuit()) {
        <sld-prop-rail-conductor-row [bus]="bus()" />
      }
      <sld-prop-text-row
        [label]="i18n.t('props.name')"
        [value]="bus().name ?? ''"
        [placeholder]="bus().id"
        [commit]="onName"
      />
      <sld-prop-textarea-row
        [label]="i18n.t('props.note')"
        [value]="bus().note ?? ''"
        [commit]="onNote"
      />
      <sld-prop-color-row
        [label]="i18n.t('props.color')"
        [value]="bus().color"
        (changed)="setColor($event)"
      />
      <div class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
        <sld-prop-number-row label="Un" [value]="un()" unit="kV" [commit]="onUn" />
      </div>
  `,
  host: { class: 'flex flex-col gap-2.5 overflow-y-auto px-3 py-3 text-xs' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldBusInspector {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly bus = input.required<Bus>();

  protected readonly circuit = select((s) => isCircuitDiagram(s.diagram));
  protected readonly un = computed(() => {
    const cur = this.bus().params ?? {};
    return typeof cur['Un'] === 'number' ? cur['Un'] : 0;
  });

  protected readonly onName = (v: string): void => {
    const name = v.trim();
    updateBusEntry(this.store, this.bus().id, { name: name === '' ? undefined : name });
  };

  protected readonly onNote = (v: string): void => {
    updateBusEntry(this.store, this.bus().id, { note: v.trim() === '' ? undefined : v.trim() });
  };

  protected setColor(c: DiagramColor): void {
    updateBusEntry(this.store, this.bus().id, { color: c === 'default' ? undefined : c });
  }

  /** `BusParams`' commit for the `Un` row. */
  protected readonly onUn = (next: ParamValue | undefined): void => {
    const id = this.bus().id;
    const bus = (this.store.getState().diagram.buses ?? []).find((b) => b.id === id) ?? this.bus();
    const params = { ...(bus.params ?? {}) };
    if (next === undefined || next === '') delete params['Un'];
    else params['Un'] = next;
    updateBusEntry(this.store, id, {
      params: Object.keys(params).length > 0 ? params : undefined,
    });
  };
}

// ---------------------------------------------------------------------------
// Junction panel — a free-standing point connection node.
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-junction',
  imports: [SldTextRow, SldTextAreaRow],
  template: `
      <div class="space-y-1">
        <div class="text-[11px] uppercase tracking-wide text-muted-foreground">
          {{ i18n.t('props.junction') }}
        </div>
        <div class="font-mono text-[12px]">{{ junction().id }}</div>
      </div>
      <sld-prop-text-row
        [label]="i18n.t('props.name')"
        [value]="junction().name ?? ''"
        [placeholder]="junction().id"
        [commit]="onName"
      />
      <sld-prop-textarea-row
        [label]="i18n.t('props.note')"
        [value]="junction().note ?? ''"
        [commit]="onNote"
      />
    @if (at(); as at) {
      <div class="flex items-center justify-between border-t border-border/40 pt-2">
        <span class="text-muted-foreground">{{ i18n.t('props.junctionPos') }}</span>
        <span class="font-mono text-[11px]">{{ round(at[0]) }}, {{ round(at[1]) }}</span>
      </div>
    }
  `,
  host: { class: 'flex flex-col gap-2.5 px-3 py-3 text-xs' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldJunctionInspector {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly junction = input.required<Junction>();

  private readonly resolved = select((s) => s.internal.junctions);
  protected readonly at = computed(() => {
    const j = this.junction();
    return j.layout?.at ?? this.resolved().get(j.id)?.world;
  });
  protected readonly round = Math.round;

  protected readonly onName = (v: string): void => {
    this.store
      .getState()
      .updateJunction(this.junction().id, { name: v.trim() === '' ? undefined : v.trim() });
  };

  protected readonly onNote = (v: string): void => {
    this.store
      .getState()
      .updateJunction(this.junction().id, { note: v.trim() === '' ? undefined : v.trim() });
  };
}
