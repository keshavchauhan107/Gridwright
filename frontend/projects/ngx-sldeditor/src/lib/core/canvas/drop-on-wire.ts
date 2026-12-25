/**
 * Drop a two-pin (series) symbol onto a wire: the symbol is inserted INTO the
 * wire. The wire is cut where the symbol lands, the symbol is turned along the
 * wire, and each half is wired to the pin on its side, so the device sits in
 * series in that conductor in one undo step.
 *
 * ngx-sldeditor addition (not in sldeditor 0.33.1, whose place tool only taps
 * buses): a host that maps the drawing onto a network needs "put a breaker on
 * this line" to mean exactly that, not a symbol floating over the line.
 *
 * Both halves keep the host wire's `ref`, `label` and `color` (they are still
 * the same conductor). A manual `path` is split at the symbol; a wire without
 * one stays auto-routed.
 */

import { libraryById } from '../element-library';
import type { Element, ElementId, LibraryEntry, LibraryTerminal, Placement, TerminalRef, Wire, WireEnd } from '../model';
import { transformPoint } from '../compiler/transforms';
import { useEditorStore, wireIdFromEnds } from '../store';
import { newPlacedElement } from '../store/id-allocator';
import { snap } from './grid';

/** How close (world units) a drop must be to a wire segment to insert into it. */
export const WIRE_DROP_PROXIMITY = 12;

type Pt = [number, number];
type Rot = 0 | 90 | 180 | 270;

export interface WireInsertion {
  newElementId: ElementId;
  wireId: string;
}

/** The symbol's two pins when they lie on one vertical line (every series device in the library). */
export function seriesPins(lib: LibraryEntry): [LibraryTerminal, LibraryTerminal] | null {
  if (lib.terminals.length !== 2 || lib.stretchable) return null;
  const [p, q] = lib.terminals;
  if (p.x !== q.x || p.y === q.y) return null;
  return p.y < q.y ? [p, q] : [q, p];
}

interface SegmentHit {
  wireId: string;
  /** Index of the segment's first point in the rendered path. */
  index: number;
  path: Pt[];
  vertical: boolean;
  dist: number;
}

/** Nearest axis-aligned wire segment long enough to hold a symbol whose pins are `span` apart. */
function nearestSegment(at: Pt, span: number): SegmentHit | null {
  const internal = useEditorStore.getState().internal;
  let best: SegmentHit | null = null;
  for (const [wireId, render] of internal.wireRenders) {
    const path = render.path;
    for (let i = 0; i + 1 < path.length; i++) {
      const [ax, ay] = path[i];
      const [bx, by] = path[i + 1];
      const vertical = ax === bx;
      if (!vertical && ay !== by) continue;
      const lo = vertical ? Math.min(ay, by) : Math.min(ax, bx);
      const hi = vertical ? Math.max(ay, by) : Math.max(ax, bx);
      if (hi - lo < span) continue;
      const along = vertical ? at[1] : at[0];
      const across = vertical ? Math.abs(at[0] - ax) : Math.abs(at[1] - ay);
      const outside = along < lo ? lo - along : along > hi ? along - hi : 0;
      const dist = Math.hypot(across, outside);
      if (dist <= WIRE_DROP_PROXIMITY && (!best || dist < best.dist)) {
        best = { wireId, index: i, path, vertical, dist };
      }
    }
  }
  return best;
}

const clamp = (v: number, lo: number, hi: number) => (v < lo ? lo : v > hi ? hi : v);

/**
 * Insert `kind` into the wire nearest to `at`. Returns null (and changes
 * nothing) when the kind is not a two-pin series symbol or no wire segment
 * long enough is within reach — the caller then places the symbol as usual.
 */
export function insertIntoWire(kind: string, at: Pt): WireInsertion | null {
  const lib = libraryById[kind];
  if (!lib) return null;
  const pins = seriesPins(lib);
  if (!pins) return null;
  const [top, bottom] = pins;
  const span = bottom.y - top.y;
  const hit = nearestSegment(at, span);
  if (!hit) return null;
  const store = useEditorStore.getState();
  const host = (store.diagram.wires ?? []).find((w) => w.id === hit.wireId);
  if (!host) return null;

  const p = hit.path[hit.index];
  const q = hit.path[hit.index + 1];
  // Along the segment: the pin nearer to the path's start (p) is wired to the
  // host's first end, the other to its second end.
  const forward = hit.vertical ? q[1] > p[1] : q[0] > p[0];
  const lo = hit.vertical ? Math.min(p[1], q[1]) : Math.min(p[0], q[0]);
  const hi = hit.vertical ? Math.max(p[1], q[1]) : Math.max(p[0], q[0]);
  const along = hit.vertical ? at[1] : at[0];
  const first = clamp(snap(along - span / 2), lo, hi - span); // where the upper/left pin lands
  const fixed = hit.vertical ? p[0] : p[1];

  // vertical: rot 0 (top pin up); horizontal: rot 270 puts the top pin on the left
  const rot: Rot = hit.vertical ? 0 : 270;
  const local = transformPoint([top.x, top.y], { at: [0, 0], rot, mirror: false });
  const pinFirst: Pt = hit.vertical ? [fixed, first] : [first, fixed];
  const placement: Placement = { at: [pinFirst[0] - local[0], pinFirst[1] - local[1]], ...(rot ? { rot } : {}) };
  const pinSecond: Pt = hit.vertical ? [fixed, first + span] : [first + span, fixed];

  const { id, name } = newPlacedElement(store.diagram, kind);
  const nearStart = (forward ? top : bottom).id; // pin met first walking the path from its start
  const nearEnd = (forward ? bottom : top).id;
  const startPt = forward ? pinFirst : pinSecond;
  const endPt = forward ? pinSecond : pinFirst;
  const a = `${id}.${nearStart}` as TerminalRef;
  const b = `${id}.${nearEnd}` as TerminalRef;
  const keep = {
    ...(host.label ? { label: host.label } : {}),
    ...(host.color ? { color: host.color } : {}),
    ...(host.ref ? { ref: host.ref } : {}),
  };
  const split = host.path && host.path.length >= 2;
  const half = (from: WireEnd, to: WireEnd, path: Pt[] | null): Wire => ({
    id: wireIdFromEnds(from, to),
    ends: [from, to],
    ...keep,
    ...(split && path && path.length >= 2 ? { path } : {}),
  });
  const before = half(host.ends[0], a, [...hit.path.slice(0, hit.index + 1), startPt]);
  const after = half(b, host.ends[1], [endPt, ...hit.path.slice(hit.index + 1)]);

  store.dispatch((d) => {
    const element: Element = { id, kind, ...(name ? { name } : {}) };
    const rest = (d.wires ?? []).filter((w) => w.id !== host.id && w.id !== before.id && w.id !== after.id);
    return {
      ...d,
      elements: [...d.elements, element],
      wires: [...rest, before, after],
      layout: { ...(d.layout ?? {}), [id]: placement },
    };
  });
  store.setSelection([id]);
  return { newElementId: id, wireId: host.id };
}
