/**
 * Port of the React original's `canvas/WireLayer.tsx`.
 *
 * Renders one polyline per Wire. Each polyline carries `data-wire-id` so
 * hit-test resolves to the specific wire (not the whole electrical node)
 * and `data-node-id` for "select-whole-node" affordances.
 *
 * Each visible wire is paired with a wider invisible hit polyline. A 1px
 * wire is too thin to comfortably click; the hit poly catches pointer
 * events within ~8px of the line and carries the same data attributes.
 *
 * Crossing ≠ connecting: where two wires of *different* electrical nodes
 * cross with no junction, the deterministically-chosen "under" wire is drawn
 * with a small gap at the crossing so it's unambiguous they aren't joined.
 * A junction dot (rendered separately) remains the only "connected" signal.
 * The hit polyline is never gapped, so selection still spans the whole wire.
 *
 * A green-yellow (PE) wire gets a second, dashed polyline in the stripe
 * colour over its green base — the IEC 60445 look of the conductor itself.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import type { AlarmLevel } from '../../../core/model';
import { inkClass } from '../../../core/lib/colors';
import { PE_STRIPE_DASHARRAY } from '../../../core/lib/circuit-marks';
import { endOwner } from '../../../core/store/group-move';
import { maxAlarm } from '../../../core/runtime/runtime-context';
import { injectRuntime, select } from '../../store/store-signal';
import { gapPath, wireCrossingCuts, type Pt } from './wire-crossings';

interface WireVm {
  id: string;
  nodeId: string | null;
  points: string;
  manual: 'true' | null;
  selected: 'true' | null;
  alarm: AlarmLevel | null;
  cls: string;
  /** Visible geometry: one polyline, or gapped sub-polylines. */
  segments: string[];
  pe: boolean;
}

const toPoints = (seg: Pt[]) => seg.map((p) => `${p[0]},${p[1]}`).join(' ');

@Component({
  selector: 'g[sld-wire-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-wire-layer', fill: 'none', stroke: 'currentColor', 'stroke-width': '1' },
  template: `
    @for (w of items(); track w.id) {
      <svg:polyline
        [attr.data-wire-id]="w.id"
        [attr.data-node-id]="w.nodeId"
        class="ole-wire-hit"
        [attr.points]="w.points"
      />
      @for (seg of w.segments; track $index) {
        <svg:polyline
          [attr.data-wire-id]="w.id"
          [attr.data-node-id]="w.nodeId"
          [attr.data-manual]="w.manual"
          [attr.data-selected]="w.selected"
          [attr.data-alarm]="w.alarm"
          [attr.class]="w.cls"
          [attr.points]="seg"
        />
      }
      @if (w.pe) {
        @for (seg of w.segments; track $index) {
          <svg:polyline
            [attr.data-selected]="w.selected"
            class="ole-pe-stripe"
            [attr.stroke-dasharray]="peDash"
            [attr.points]="seg"
          />
        }
      }
    }
  `,
})
export class SldWireLayer {
  private readonly wireRenders = select((s) => s.internal.wireRenders);
  private readonly terminalToNode = select((s) => s.internal.terminalToNode);
  private readonly wires = select((s) => s.diagram.wires);
  private readonly selectedWire = select((s) => s.selectedWire);
  private readonly selectedNode = select((s) => s.selectedNode);
  private readonly runtime = injectRuntime();
  protected readonly peDash = PE_STRIPE_DASHARRAY;

  /** wireId → electrical node. Geometry only: independent of selection. */
  private readonly wireToNode = computed(() => {
    const terminalToNode = this.terminalToNode();
    const out = new Map<string, string>();
    for (const w of this.wires() ?? []) {
      const node = terminalToNode.get(w.ends[0]);
      if (node) out.set(w.id, node);
    }
    return out;
  });

  /**
   * Crossing gaps. Their own computed, so selecting or hovering (which only
   * changes `data-selected`) never recomputes the geometry of a big drawing.
   */
  private readonly cuts = computed(() => {
    const wireToNode = this.wireToNode();
    return wireCrossingCuts(this.wireRenders().values(), (id) => wireToNode.get(id));
  });

  protected readonly items = computed<WireVm[]>(() => {
    const runtime = this.runtime().props;
    const selectedWire = this.selectedWire();
    const selectedNode = this.selectedNode();

    // Build a quick wireId → nodeId lookup so each rendered polyline knows
    // its containing electrical node. In the same pass, a wire inherits the
    // alarm of whatever it is attached to: "the symbol AND the wires leaving
    // it" light up together, and a wire between two alarmed devices takes the
    // worse of the two. Deliberately per-wire, not per-node — the whole net
    // turning red would say "de-energised", which is a different feature.
    const wireToNode = this.wireToNode();
    const wireAlarm = new Map<string, AlarmLevel>();
    const live = Object.keys(runtime).length > 0;
    for (const w of live ? (this.wires() ?? []) : []) {
      const level = maxAlarm(
        runtime[endOwner(w.ends[0])]?.alarm,
        runtime[endOwner(w.ends[1])]?.alarm,
      );
      if (level !== 'none') wireAlarm.set(w.id, level);
    }

    const renders = Array.from(this.wireRenders().values()).filter((r) => r.path.length >= 2);
    const cuts = this.cuts();

    return renders.map((r) => {
      const path = r.path as Pt[];
      const nodeId = wireToNode.get(r.wireId);
      const isWireSelected = selectedWire === r.wireId;
      const isNodeSelected = selectedNode != null && selectedNode === nodeId;
      const bySeg = cuts.get(r.wireId);
      // Visible geometry: a single polyline, or gapped sub-polylines where
      // this wire crosses under another net.
      const visibleSegments = bySeg ? gapPath(path, bySeg) : [path];
      const ink = inkClass(r.color);
      return {
        id: r.wireId,
        nodeId: nodeId ?? null,
        points: toPoints(path),
        manual: r.userEdited ? 'true' : null,
        selected: isWireSelected || isNodeSelected ? 'true' : null,
        alarm: wireAlarm.get(r.wireId) ?? null,
        cls: ink ? `ole-wire ${ink}` : 'ole-wire',
        segments: visibleSegments.map(toPoints),
        pe: r.color === 'green-yellow',
      };
    });
  });
}
