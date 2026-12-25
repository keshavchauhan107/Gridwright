/**
 * Port of the React original's `canvas/TerminalLayer.tsx`.
 *
 * Renders a `<circle>` per terminal at its world coords. Hidden by default;
 * the wire tool reveals them via the `.tool-wire` class on the canvas root.
 * In select mode, terminals on currently-selected elements are also revealed
 * so the user can grab one to drag-connect without switching tools.
 * `data-connected` distinguishes solid (connected) from hollow (dangling).
 *
 * Selected stretchable elements (e.g. busbar) get their terminals suppressed
 * here because `BusHandles` already draws a larger grip at the same world
 * coords — showing both produces visible "double" control points.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { select } from '../../store/store-signal';

interface TerminalVm {
  ref: string;
  x: number;
  y: number;
  elementId: string;
  nodeId: string | null;
  connected: 'true' | 'false';
  active: 'true' | null;
  onSelected: 'true' | null;
}

@Component({
  selector: 'g[sld-terminal-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-terminal-layer' },
  template: `
    @for (t of items(); track t.ref) {
      <svg:circle
        [attr.cx]="t.x"
        [attr.cy]="t.y"
        r="3"
        [attr.data-element-id]="t.elementId"
        [attr.data-terminal-id]="t.ref"
        [attr.data-node-id]="t.nodeId"
        [attr.data-connected]="t.connected"
        [attr.data-active]="t.active"
        [attr.data-on-selected]="t.onSelected"
        class="ole-terminal"
      />
    }
  `,
})
export class SldTerminalLayer {
  private readonly terminals = select((s) => s.internal.terminals);
  private readonly terminalToNode = select((s) => s.internal.terminalToNode);
  private readonly wireFrom = select((s) => s.wireFromTerminal);
  private readonly selection = select((s) => s.selection);

  protected readonly items = computed<TerminalVm[]>(() => {
    const terminalToNode = this.terminalToNode();
    const wireFrom = this.wireFrom();
    const selectionSet = new Set<string>(this.selection());
    return Array.from(this.terminals().values()).map((t) => {
      const nodeId = terminalToNode.get(t.ref);
      return {
        ref: t.ref,
        x: t.world[0],
        y: t.world[1],
        elementId: t.elementId,
        nodeId: nodeId ?? null,
        connected: nodeId !== undefined ? 'true' : 'false',
        active: wireFrom === t.ref ? 'true' : null,
        onSelected: selectionSet.has(t.elementId) ? 'true' : null,
      };
    });
  });
}
