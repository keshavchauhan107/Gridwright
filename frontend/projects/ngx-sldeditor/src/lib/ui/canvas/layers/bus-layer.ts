/**
 * Port of the React original's `canvas/BusLayer.tsx`.
 *
 * Renders one `<g>` per bus. Each bus is a horizontal or vertical line
 * segment whose length is `geometry.span` and direction is given by
 * `geometry.axis` (x → horizontal, y → vertical). Tagged with `data-bus-id`
 * so hit-test can identify clicks on the bus body.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { inkClass } from '../../../core/lib/colors';
import { alarmAttr, qualityAttr } from '../../../core/runtime/runtime-context';
import { busStrokeWidth, PE_STRIPE_DASHARRAY } from '../../../core/lib/circuit-marks';
import { injectRuntime, select } from '../../store/store-signal';

/** Invisible click target wider than the visible stroke, mirroring
 *  ElementLayer's `HitRect`. */
const HIT_WIDTH = 12;

interface BusVm {
  id: string;
  nodeId: string | null;
  selected: 'true' | null;
  nodeRelated: 'true' | null;
  alarm: string | null;
  quality: string | null;
  cls: string;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
  hx: number;
  hy: number;
  hw: number;
  hh: number;
  pe: boolean;
}

@Component({
  selector: 'g[sld-bus-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-bus-layer' },
  template: `
    @for (b of items(); track b.id) {
      <svg:g
        [attr.data-bus-id]="b.id"
        [attr.data-element-id]="b.id"
        [attr.data-node-id]="b.nodeId"
        [attr.data-selected]="b.selected"
        [attr.data-node-related]="b.nodeRelated"
        [attr.data-alarm]="b.alarm"
        [attr.data-quality]="b.quality"
        [attr.class]="b.cls"
      >
        <svg:rect
          [attr.x]="b.hx"
          [attr.y]="b.hy"
          [attr.width]="b.hw"
          [attr.height]="b.hh"
          fill="transparent"
          class="ole-bus-hit"
        />
        <svg:line
          [attr.x1]="b.x1"
          [attr.y1]="b.y1"
          [attr.x2]="b.x2"
          [attr.y2]="b.y2"
          stroke="currentColor"
          [attr.stroke-width]="strokeWidth()"
          stroke-linecap="round"
          fill="none"
        />
        @if (b.pe) {
          <!-- A green-yellow (PE) rail is striped like a PE wire. -->
          <svg:line
            [attr.x1]="b.x1"
            [attr.y1]="b.y1"
            [attr.x2]="b.x2"
            [attr.y2]="b.y2"
            [attr.data-selected]="b.selected"
            class="ole-pe-stripe"
            [attr.stroke-width]="strokeWidth()"
            [attr.stroke-dasharray]="peDash"
          />
        }
      </svg:g>
    }
  `,
})
export class SldBusLayer {
  private readonly buses = select((s) => s.internal.buses);
  private readonly selection = select((s) => s.selection);
  private readonly selectedNode = select((s) => s.selectedNode);
  private readonly nodes = select((s) => s.internal.nodes);
  private readonly terminalToNode = select((s) => s.internal.terminalToNode);
  // A busbar on a single-line diagram, a supply rail (conductor weight) on a
  // circuit diagram.
  protected readonly strokeWidth = select((s) => busStrokeWidth(s.internal.diagramType));
  // A bus is a legal binding target too (see `Binding.target`).
  private readonly runtime = injectRuntime();
  protected readonly peDash = PE_STRIPE_DASHARRAY;

  protected readonly items = computed<BusVm[]>(() => {
    const buses = this.buses();
    const runtime = this.runtime().props;
    const terminalToNode = this.terminalToNode();
    const selSet = new Set(this.selection());

    // Buses whose ConnectivityNode is selected get a halo. A bare end may be a
    // bus or a junction — only buses live in this layer, so guard with a bus
    // lookup.
    const nodeRelatedBuses = new Set<string>();
    const selectedNode = this.selectedNode();
    if (selectedNode) {
      const node = this.nodes().get(selectedNode);
      if (node) {
        for (const end of node.terminals) {
          if (!end.includes('.') && buses.has(end)) nodeRelatedBuses.add(end);
        }
      }
    }

    const out: BusVm[] = [];
    for (const { bus, geometry } of buses.values()) {
      const { axis, at, span } = geometry;
      const half = span / 2;
      const rt = runtime[bus.id];
      if (rt?.visible === false) continue;
      // Wide invisible rect along the bus axis — gives a comfortable
      // click target without thickening the visible line.
      const hitHalf = HIT_WIDTH / 2;
      const ink = inkClass(bus.color);
      out.push({
        id: bus.id,
        // Use the wire end's node id (if any) for `data-node-id` so a click
        // on the bus body resolves to its electrical node, mirroring the
        // wire layer's tagging convention.
        nodeId: terminalToNode.get(bus.id) ?? null,
        selected: selSet.has(bus.id) ? 'true' : null,
        nodeRelated: nodeRelatedBuses.has(bus.id) ? 'true' : null,
        alarm: alarmAttr(rt) ?? null,
        quality: qualityAttr(rt) ?? null,
        cls: ink ? `ole-bus ${ink}` : 'ole-bus',
        x1: axis === 'x' ? at[0] - half : at[0],
        y1: axis === 'x' ? at[1] : at[1] - half,
        x2: axis === 'x' ? at[0] + half : at[0],
        y2: axis === 'x' ? at[1] : at[1] + half,
        hx: axis === 'x' ? at[0] - half : at[0] - hitHalf,
        hy: axis === 'x' ? at[1] - hitHalf : at[1] - half,
        hw: axis === 'x' ? span : HIT_WIDTH,
        hh: axis === 'x' ? HIT_WIDTH : span,
        pe: bus.color === 'green-yellow',
      });
    }
    return out;
  });
}
