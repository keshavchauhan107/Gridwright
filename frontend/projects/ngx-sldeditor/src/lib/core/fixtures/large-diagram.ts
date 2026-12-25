/**
 * Synthetic large feeder — a test / benchmark helper, not shipped data.
 *
 * Shaped like a rendered distribution feeder (docs/sld-document.md §4): one
 * head busbar, `columns` laterals of `rows` series devices each, every device
 * with an explicit placement and every wire with an explicit `path`, so a
 * correct editor neither auto-lays-out nor auto-routes anything. Every item
 * carries a host `ref`, like a rendered document.
 */

import { compile } from '../compiler';
import type { DiagramFile, Element, Placement, Wire, WireEnd } from '../model';
import { wireIdFromEnds } from '../store/id-allocator';

const SERIES = ['breaker', 'load-switch', 'fuse', 'recloser', 'sectionalizer'] as const;
const COLUMN_PITCH = 160;
const ROW_PITCH = 80;

export interface LargeDiagramOptions {
  /** Number of laterals. */
  columns?: number;
  /** Devices per lateral (the last one is a load). */
  rows?: number;
}

/** `columns × rows` elements (default 60 × 50 = 3000), one busbar, one wire per element. */
export function largeDiagram(opts: LargeDiagramOptions = {}): DiagramFile {
  const columns = opts.columns ?? 60;
  const rows = opts.rows ?? 50;
  const elements: Element[] = [];
  const layout: Record<string, Placement> = {};
  for (let c = 0; c < columns; c++) {
    for (let r = 0; r < rows; r++) {
      const last = r === rows - 1;
      const kind = last ? 'load' : SERIES[(c + r) % SERIES.length];
      const id = `${kind.replace(/-/g, '_')}_${c}_${r}`;
      elements.push({
        id,
        kind,
        name: `${last ? 'LD' : 'D'}${c}-${r}`,
        ref: `${last ? 'spot_load' : 'breaker'}:${c}-${r}`,
        equipment: { type: last ? 'spot_load' : 'breaker', id: 'TYPE-1' },
        ...(last ? {} : { state: { open: false } }),
      });
      layout[id] = { at: [c * COLUMN_PITCH, 100 + r * ROW_PITCH] };
    }
  }
  const base: DiagramFile = {
    version: '1',
    meta: {
      title: 'Synthetic feeder',
      gridplan: { format: 'gridplan.sld', format_version: '2.0.0', feeder_code: 'SYN', revision: 1, source: 'auto' },
    },
    elements,
    buses: [
      {
        id: 'bus_head',
        ref: 'node:HEAD',
        name: 'HEAD',
        layout: { at: [((columns - 1) * COLUMN_PITCH) / 2, 0], span: columns * COLUMN_PITCH },
      },
    ],
    junctions: [],
    wires: [],
    layout,
  };

  // Terminal positions come from the compiler, so the paths land on the pins
  // exactly as a backend render (which uses the same symbol catalogue) would.
  const model = compile(base);
  const pins = (id: string) => model.elementToTerminals.get(id) ?? [];
  const world = (ref: string) => model.terminals.get(ref as never)!.world as [number, number];
  const wires: Wire[] = [];
  let i = 0;
  for (let c = 0; c < columns; c++) {
    let prev: WireEnd = 'bus_head';
    let prevAt: [number, number] = [c * COLUMN_PITCH, 0];
    for (let r = 0; r < rows; r++) {
      const el = elements[i++];
      const [first, second] = pins(el.id);
      const at = world(first);
      // An L-shaped path when the pins are not in one column (transformer-like symbols).
      const path: [number, number][] =
        at[0] === prevAt[0] ? [prevAt, at] : [prevAt, [prevAt[0], at[1]], at];
      wires.push({
        id: wireIdFromEnds(prev, first as WireEnd),
        ends: [prev, first as WireEnd],
        ref: `section:S${c}-${r}`,
        path,
      });
      if (second) {
        prev = second as WireEnd;
        prevAt = world(second);
      }
    }
  }
  return { ...base, wires };
}
