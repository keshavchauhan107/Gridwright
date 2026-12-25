/**
 * Wire and connectivity-node inspectors — ports of `WirePanel` and
 * `NodePanel` from the React original's `PropertyPanel.tsx`. Both are
 * re-created per selected id by the parent.
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
} from '@angular/core';
import type { DiagramColor, WireId } from '../../../core/model';
import { SldI18n } from '../../i18n/i18n.service';
import { injectEditorStore, select, shallowEqual } from '../../store/store-signal';
import { SldConductorRow } from './conductor-rows';
import { SldColorRow, SldTextRow } from './fields';

// ---------------------------------------------------------------------------
// Wire inspector — shows the two endpoints and a "select whole node" action.
// ---------------------------------------------------------------------------

interface EndView {
  id: string;
  label: string;
  pin?: string;
}

@Component({
  selector: 'sld-prop-wire',
  imports: [SldConductorRow, SldTextRow, SldColorRow],
  template: `
    @if (wire(); as w) {
      <div class="flex flex-col gap-3 px-3 py-3 text-xs">
        <div class="space-y-1">
          <div class="text-[11px] uppercase tracking-wide text-muted-foreground">
            {{ i18n.t('props.wire') }}
          </div>
          <div class="font-mono text-[12px]">{{ w.id }}</div>
        </div>
        <sld-prop-conductor-row [wireIds]="ownIds()" />
        <sld-prop-text-row
          [label]="i18n.t('props.label')"
          [value]="w.label ?? ''"
          [placeholder]="i18n.t('props.labelPlaceholder')"
          [commit]="onLabel"
        />
        <sld-prop-color-row
          [label]="i18n.t('props.color')"
          [value]="w.color"
          (changed)="setColor($event)"
        />
        <ul class="space-y-0.5 border-t border-border/40 pt-2">
          @for (e of ends(); track $index) {
            <li
              class="flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 hover:bg-accent"
              (click)="selectEnd(e.id)"
            >
              <span class="flex-1 truncate font-mono text-[11px]">{{ e.id }}</span>
              <span class="truncate text-[10px] text-muted-foreground">{{ e.label }}</span>
              @if (e.pin) {
                <span class="font-mono text-[10px] text-muted-foreground/80">{{ e.pin }}</span>
              }
            </li>
          }
        </ul>
        @if (nodeId(); as nid) {
          <button
            type="button"
            class="self-start rounded-md border border-border/60 px-2 py-1 text-[11px] text-muted-foreground hover:bg-accent"
            (click)="selectNode(nid)"
          >
            {{ i18n.t('props.selectWholeNode') }}
          </button>
        }
      </div>
    } @else {
      <div class="px-4 py-5 text-center text-xs text-muted-foreground">
        {{ i18n.t('props.wireNotFound', { id: wireId() }) }}
      </div>
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldWireInspector {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly wireId = input.required<WireId>();

  private readonly wires = select((s) => s.diagram.wires);
  private readonly elements = select((s) => s.diagram.elements);
  private readonly buses = select((s) => s.diagram.buses);
  private readonly junctions = select((s) => s.diagram.junctions);
  private readonly terminalToNode = select((s) => s.internal.terminalToNode);

  protected readonly wire = computed(() =>
    (this.wires() ?? []).find((w) => w.id === this.wireId()),
  );
  protected readonly ownIds = computed(() => [this.wireId()], { equal: shallowEqual });
  protected readonly nodeId = computed(() => {
    const w = this.wire();
    return w ? this.terminalToNode().get(w.ends[0]) : undefined;
  });

  protected readonly ends = computed<EndView[]>(() => {
    const wire = this.wire();
    if (!wire) return [];
    const elemById = new Map(this.elements().map((e) => [e.id, e]));
    const busById = new Map((this.buses() ?? []).map((b) => [b.id, b]));
    const junctionById = new Map((this.junctions() ?? []).map((j) => [j.id, j]));
    const describeEnd = (end: string): EndView => {
      if (!end.includes('.')) {
        const b = busById.get(end);
        if (b) return { id: end, label: b.name ?? end };
        const j = junctionById.get(end);
        return { id: end, label: j?.name ?? end };
      }
      const dot = end.indexOf('.');
      const elId = end.slice(0, dot);
      const pin = end.slice(dot + 1);
      const el = elemById.get(elId);
      return { id: elId, label: el?.name ?? elId, pin };
    };
    return [describeEnd(wire.ends[0]), describeEnd(wire.ends[1])];
  });

  protected readonly onLabel = (v: string): void => {
    this.store
      .getState()
      .updateWire(this.wireId(), { label: v.trim() === '' ? undefined : v.trim() });
  };

  protected setColor(c: DiagramColor): void {
    this.store.getState().updateWire(this.wireId(), { color: c === 'default' ? undefined : c });
  }

  protected selectEnd(id: string): void {
    this.store.getState().setSelection([id]);
  }

  protected selectNode(nodeId: string): void {
    this.store.getState().setSelectedNode(nodeId);
  }
}

// ---------------------------------------------------------------------------
// Connectivity-node panel — shown when a wire is the selected target.
// ---------------------------------------------------------------------------

@Component({
  selector: 'sld-prop-node',
  imports: [SldConductorRow],
  template: `
    @if (node(); as n) {
      <div class="flex flex-col gap-3 px-3 py-3 text-xs">
        <div class="space-y-1">
          <div class="text-[11px] uppercase tracking-wide text-muted-foreground">
            {{ i18n.t('props.node') }}
          </div>
          <div class="font-mono text-[12px]">{{ n.id }}</div>
          <div class="text-[11px] text-muted-foreground">
            {{ i18n.t('props.nodeStats', { terminals: n.terminals.length, elements: byElement().length }) }}
          </div>
        </div>

        <!-- A node is one potential: a preset colours every wire on it and
             writes the designation once, on its longest wire. -->
        <sld-prop-conductor-row [node]="true" [wireIds]="nodeWireIds()" />

        <ul class="space-y-0.5 border-t border-border/40 pt-2">
          @for (row of byElement(); track row.id) {
            <li
              class="flex cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 hover:bg-accent"
              (click)="select(row.id)"
              [title]="i18n.t('props.selectElement', { label: row.id })"
            >
              <span class="flex-1 truncate font-mono text-[11px]">{{ row.id }}</span>
              <span class="truncate text-[10px] text-muted-foreground">{{ row.name }}</span>
              <span class="font-mono text-[10px] text-muted-foreground/80">{{ row.pins }}</span>
            </li>
          }
        </ul>
      </div>
    } @else {
      <div class="px-4 py-5 text-center text-xs text-muted-foreground">
        {{ i18n.t('props.nodeNotFound', { id: nodeId() }) }}
      </div>
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldNodeInspector {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  readonly nodeId = input.required<string>();

  private readonly nodes = select((s) => s.internal.nodes);
  private readonly elements = select((s) => s.diagram.elements);
  private readonly wires = select((s) => s.diagram.wires);
  private readonly terminalToNode = select((s) => s.internal.terminalToNode);

  protected readonly node = computed(() => this.nodes().get(this.nodeId()));

  // Group terminals by element so the list reads "QF1: a, b" rather than
  // a flat 1-per-row blob.
  protected readonly byElement = computed(() => {
    const node = this.node();
    if (!node) return [];
    const byElement = new Map<string, string[]>();
    for (const ref of node.terminals) {
      const dot = ref.indexOf('.');
      if (dot < 0) continue;
      const eId = ref.slice(0, dot);
      const pin = ref.slice(dot + 1);
      const arr = byElement.get(eId) ?? [];
      arr.push(pin);
      byElement.set(eId, arr);
    }
    const elById = new Map(this.elements().map((e) => [e.id, e]));
    return [...byElement.entries()].map(([id, pins]) => ({
      id,
      name: elById.get(id)?.name ?? '',
      pins: pins.join(', '),
    }));
  });

  protected readonly nodeWireIds = computed(
    () => {
      const nodeId = this.nodeId();
      const t2n = this.terminalToNode();
      return (this.wires() ?? []).filter((w) => t2n.get(w.ends[0]) === nodeId).map((w) => w.id);
    },
    { equal: shallowEqual },
  );

  protected select(id: string): void {
    this.store.getState().setSelection([id]);
  }
}
