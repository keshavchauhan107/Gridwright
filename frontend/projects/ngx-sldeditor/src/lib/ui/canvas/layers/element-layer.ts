/**
 * Port of the React original's `canvas/ElementLayer.tsx`.
 *
 * Renders one `<g>` per element. The library SVG fragment is inlined verbatim
 * (via `[sldSvgContent]`) — the library JSON is build-time content, not user
 * input.
 *
 * Each `<g>` carries `data-element-id` so tools can hit-test via
 * `event.target.closest('[data-element-id]')` without component state.
 * Selection state is reflected as `data-selected="true"` so CSS / overlays can
 * react without re-rendering this layer's children.
 *
 * Every element gets an invisible `<rect>` covering the library viewBox
 * (`HitRect`) and an invisible screen-space band down its long axis
 * (`HitPad`) so thin symbols stay comfortable to click (see styles).
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import type { LibraryEntry } from '../../../core/model';
import { transformAttr } from '../../../core/canvas/transform-attr';
import { compensateStrokes } from '../../../core/lib/symbol-scale';
import { inkClass } from '../../../core/lib/colors';
import { alarmAttr, qualityAttr } from '../../../core/runtime/runtime-context';
import { injectRuntime, select } from '../../store/store-signal';
import { SvgContentDirective } from '../../shared/svg-content.directive';

interface BBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

const viewBoxCache = new Map<string, BBox | null>();
function parseViewBox(s: string): BBox | null {
  let hit = viewBoxCache.get(s);
  if (hit !== undefined) return hit;
  const parts = s.trim().split(/\s+/).map(Number);
  hit =
    parts.length !== 4 || parts.some((n) => Number.isNaN(n))
      ? null
      : { x: parts[0], y: parts[1], w: parts[2], h: parts[3] };
  viewBoxCache.set(s, hit);
  return hit;
}

interface HitPad {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

function hitPad(bb: BBox): HitPad {
  const tall = bb.h >= bb.w;
  const cx = bb.x + bb.w / 2;
  const cy = bb.y + bb.h / 2;
  return {
    x1: tall ? cx : bb.x,
    y1: tall ? bb.y : cy,
    x2: tall ? cx : bb.x + bb.w,
    y2: tall ? bb.y + bb.h : cy,
  };
}

interface ElementVm {
  id: string;
  known: boolean;
  transform: string;
  cls: string;
  selected: 'true' | null;
  nodeRelated: 'true' | null;
  alarm: string | null;
  quality: string | null;
  box: BBox | null;
  pad: HitPad | null;
  svg: string;
  terminalLabels: string | null;
}

@Component({
  selector: 'g[sld-element-layer]',
  imports: [SvgContentDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-element-layer' },
  template: `
    @for (el of items(); track el.id) {
      @if (el.known) {
        <svg:g
          [attr.data-element-id]="el.id"
          [attr.data-selected]="el.selected"
          [attr.data-node-related]="el.nodeRelated"
          [attr.data-alarm]="el.alarm"
          [attr.data-quality]="el.quality"
          [attr.transform]="el.transform"
          [attr.class]="el.cls"
        >
          @if (el.pad; as p) {
            <svg:line
              class="ole-element-hit-pad"
              [attr.x1]="p.x1"
              [attr.y1]="p.y1"
              [attr.x2]="p.x2"
              [attr.y2]="p.y2"
              vector-effect="non-scaling-stroke"
            />
          }
          @if (el.box; as b) {
            <svg:rect
              class="ole-element-hit"
              [attr.x]="b.x"
              [attr.y]="b.y"
              [attr.width]="b.w"
              [attr.height]="b.h"
            />
          }
          <svg:g [sldSvgContent]="el.svg" />
          @if (el.terminalLabels) {
            <!-- Pin digits — hidden unless wiring/selected (see styles). -->
            <svg:g class="ole-terminal-labels" [sldSvgContent]="el.terminalLabels" />
          }
        </svg:g>
      } @else {
        <!-- Unknown kind → small red placeholder square. -->
        <svg:g
          [attr.data-element-id]="el.id"
          [attr.data-selected]="el.selected"
          [attr.data-node-related]="el.nodeRelated"
          [attr.transform]="el.transform"
          class="ole-element ole-element--unknown"
        >
          <svg:rect
            x="-10"
            y="-10"
            width="20"
            height="20"
            fill="none"
            stroke="#EF4444"
            stroke-width="1"
            stroke-dasharray="2 2"
          />
          <svg:text
            x="0"
            y="4"
            font-size="8"
            fill="#EF4444"
            text-anchor="middle"
            font-family="system-ui, sans-serif"
          >?</svg:text>
        </svg:g>
      }
    }
  `,
})
export class SldElementLayer {
  private readonly elements = select((s) => s.internal.elements);
  private readonly layout = select((s) => s.internal.layout);
  private readonly selection = select((s) => s.selection);
  private readonly selectedNode = select((s) => s.selectedNode);
  private readonly nodes = select((s) => s.internal.nodes);
  // Circuit diagrams print pin designations themselves (PinLabelLayer), so
  // the library's own pin-digit glyphs would show the same pin twice.
  private readonly circuit = select((s) => s.internal.diagramType === 'circuit');
  // Live data (viewer only — empty in the editor).
  private readonly runtime = injectRuntime();

  protected readonly items = computed<ElementVm[]>(() => {
    const layout = this.layout();
    const selSet = new Set(this.selection());
    const runtime = this.runtime().props;
    const circuit = this.circuit();

    // Elements that have at least one terminal in the selected
    // ConnectivityNode get a halo to show "this is what the wire connects".
    const nodeRelated = new Set<string>();
    const selectedNode = this.selectedNode();
    if (selectedNode) {
      const node = this.nodes().get(selectedNode);
      if (node) {
        for (const ref of node.terminals) {
          const dot = ref.indexOf('.');
          if (dot > 0) nodeRelated.add(ref.slice(0, dot));
        }
      }
    }

    const out: ElementVm[] = [];
    for (const re of this.elements().values()) {
      const id = re.element.id;
      const place = layout.get(id);
      if (!place) continue;
      const rt = runtime[id];
      if (rt?.visible === false) continue;
      const lib: LibraryEntry | undefined = re.libraryDef;
      const ink = inkClass(re.element.color);
      const box = lib ? parseViewBox(lib.viewBox) : null;
      out.push({
        id,
        known: !!lib,
        transform: transformAttr(place),
        // The library SVG carries literal black; the stylesheet rewrites that
        // to `currentColor`, so an ink class recolours the whole symbol.
        cls: ink ? `ole-element ${ink}` : 'ole-element',
        selected: selSet.has(id) ? 'true' : null,
        nodeRelated: nodeRelated.has(id) ? 'true' : null,
        alarm: alarmAttr(rt) ?? null,
        quality: qualityAttr(rt) ?? null,
        box,
        pad: box ? hitPad(box) : null,
        svg: lib ? compensateStrokes(lib.svg, place.scale) : '',
        terminalLabels: lib?.terminalLabelsSvg && !circuit ? lib.terminalLabelsSvg : null,
      });
    }
    return out;
  });
}
