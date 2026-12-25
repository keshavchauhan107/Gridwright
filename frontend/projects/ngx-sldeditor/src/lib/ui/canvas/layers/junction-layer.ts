/**
 * Port of the React original's `canvas/JunctionLayer.tsx`.
 *
 * Renders one `<circle>` per junction — a free-standing point connection node
 * (first-class peer to `Bus`). Tagged with `data-junction-id` so hit-test and
 * the wire tool can attach to it, and `data-node-id` so a click resolves to
 * the junction's electrical node, mirroring the bus/wire tagging convention.
 *
 * Following the schematic solder-dot convention, only *electrical* junctions —
 * where 3+ conductors meet (`degree >= 3`, tagged `data-solder`) — show a dot
 * at rest. Low-degree junctions (a corner or pass-through) stay hidden until
 * the user needs them: CSS reveals the dot on hover of the junction or a
 * connected wire, while a drawing/placing tool is active, or on selection.
 * The wider transparent hit circle keeps every junction clickable regardless.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { select } from '../../store/store-signal';

const DOT_R = 2.5;
/** Wider invisible target for comfortable clicking, mirroring the bus hit-rect. */
const HIT_R = 9;
/** Wire-pull handle, shown on a solo-selected junction: drag it to start a wire
 *  from the junction (dragging the dot itself still moves the junction). Offset
 *  up-and-right of the dot so it never overlaps the move target. */
const WIRE_HANDLE_DX = 13;
const WIRE_HANDLE_DY = -13;
const WIRE_HANDLE_R = 4.5;
const WIRE_HANDLE_HIT_R = 8;

interface JunctionVm {
  id: string;
  nodeId: string | null;
  solder: 'true' | null;
  selected: 'true' | null;
  nodeRelated: 'true' | null;
  x: number;
  y: number;
  soloSelected: boolean;
  hx: number;
  hy: number;
}

@Component({
  selector: 'g[sld-junction-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-junction-layer' },
  template: `
    @for (j of items(); track j.id) {
      <svg:g
        [attr.data-junction-id]="j.id"
        [attr.data-element-id]="j.id"
        [attr.data-node-id]="j.nodeId"
        [attr.data-solder]="j.solder"
        [attr.data-selected]="j.selected"
        [attr.data-node-related]="j.nodeRelated"
        class="ole-junction"
      >
        <svg:circle [attr.cx]="j.x" [attr.cy]="j.y" [attr.r]="hitR" fill="transparent" class="ole-junction-hit" />
        <svg:circle [attr.cx]="j.x" [attr.cy]="j.y" [attr.r]="dotR" class="ole-junction-dot" />
        @if (j.soloSelected) {
          <svg:g class="ole-junction-wire-handle-group">
            <svg:line [attr.x1]="j.x" [attr.y1]="j.y" [attr.x2]="j.hx" [attr.y2]="j.hy" class="ole-junction-wire-handle-stem" />
            <svg:circle
              [attr.cx]="j.hx"
              [attr.cy]="j.hy"
              [attr.r]="handleHitR"
              fill="transparent"
              class="ole-junction-wire-handle"
            />
            <svg:circle [attr.cx]="j.hx" [attr.cy]="j.hy" [attr.r]="handleR" class="ole-junction-wire-handle-dot" />
          </svg:g>
        }
      </svg:g>
    }
  `,
})
export class SldJunctionLayer {
  private readonly junctions = select((s) => s.internal.junctions);
  private readonly selection = select((s) => s.selection);
  private readonly selectedNode = select((s) => s.selectedNode);
  private readonly nodes = select((s) => s.internal.nodes);
  private readonly terminalToNode = select((s) => s.internal.terminalToNode);

  protected readonly dotR = DOT_R;
  protected readonly hitR = HIT_R;
  protected readonly handleR = WIRE_HANDLE_R;
  protected readonly handleHitR = WIRE_HANDLE_HIT_R;

  protected readonly items = computed<JunctionVm[]>(() => {
    const selection = this.selection();
    const selSet = new Set(selection);
    const terminalToNode = this.terminalToNode();

    const nodeRelated = new Set<string>();
    const selectedNode = this.selectedNode();
    if (selectedNode) {
      const node = this.nodes().get(selectedNode);
      if (node) for (const end of node.terminals) nodeRelated.add(end);
    }

    return Array.from(this.junctions().values()).map(({ junction, world, degree }) => ({
      id: junction.id,
      nodeId: terminalToNode.get(junction.id) ?? null,
      solder: degree >= 3 ? 'true' : null,
      selected: selSet.has(junction.id) ? 'true' : null,
      nodeRelated: nodeRelated.has(junction.id) ? 'true' : null,
      x: world[0],
      y: world[1],
      soloSelected: selection.length === 1 && selection[0] === junction.id,
      hx: world[0] + WIRE_HANDLE_DX,
      hy: world[1] + WIRE_HANDLE_DY,
    }));
  });
}
