/**
 * Crossing-gap geometry used by `SldWireLayer` — the module-private helpers of
 * the React original's `canvas/WireLayer.tsx`, moved out of the component so
 * they can be tested without Angular.
 */

export type Pt = [number, number];

/** World-space half-width of the break drawn where a wire crosses under. */
export const GAP_HALF = 4;

/** Strictly-interior intersection of two segments, or null. */
export function crossPoint(p1: Pt, p2: Pt, p3: Pt, p4: Pt): Pt | null {
  const d1x = p2[0] - p1[0];
  const d1y = p2[1] - p1[1];
  const d2x = p4[0] - p3[0];
  const d2y = p4[1] - p3[1];
  const den = d1x * d2y - d1y * d2x;
  if (Math.abs(den) < 1e-9) return null; // parallel / collinear
  const t = ((p3[0] - p1[0]) * d2y - (p3[1] - p1[1]) * d2x) / den;
  const u = ((p3[0] - p1[0]) * d1y - (p3[1] - p1[1]) * d1x) / den;
  const eps = 1e-6;
  if (t <= eps || t >= 1 - eps || u <= eps || u >= 1 - eps) return null;
  return [p1[0] + t * d1x, p1[1] + t * d1y];
}

/** Split a polyline into sub-polylines, opening a 2·GAP_HALF gap at each cut. */
export function gapPath(path: Pt[], cutsBySeg: Map<number, Pt[]>): Pt[][] {
  const out: Pt[][] = [];
  let cur: Pt[] = [path[0]];
  for (let i = 0; i < path.length - 1; i++) {
    const a = path[i];
    const b = path[i + 1];
    const cuts = cutsBySeg.get(i);
    if (!cuts || cuts.length === 0) {
      cur.push(b);
      continue;
    }
    const dx = b[0] - a[0];
    const dy = b[1] - a[1];
    const len = Math.hypot(dx, dy) || 1;
    const ux = dx / len;
    const uy = dy / len;
    const along = (p: Pt) => (p[0] - a[0]) * ux + (p[1] - a[1]) * uy;
    const sorted = cuts.slice().sort((p, q) => along(p) - along(q));
    for (const c of sorted) {
      const d = along(c);
      const d1 = Math.max(0, d - GAP_HALF);
      const d2 = Math.min(len, d + GAP_HALF);
      cur.push([a[0] + ux * d1, a[1] + uy * d1]);
      out.push(cur);
      cur = [[a[0] + ux * d2, a[1] + uy * d2]];
    }
    cur.push(b);
  }
  out.push(cur);
  return out.filter((s) => s.length >= 2);
}

/** Cut points of one wire, grouped by the index of the segment they fall on. */
export type WireCuts = Map<number, Pt[]>;

/** World size of a spatial-hash cell (a few grid columns of a rendered feeder). */
const CELL = 160;

/**
 * Where wires of *different* electrical nodes cross. For each crossing the
 * "under" wire (the smaller wire id — deterministic) gets a cut point.
 *
 * The original compared every segment with every other one, which is fine
 * for a substation and quadratic on a feeder: 3000 wires took ~100 ms on
 * every repaint. Segments are bucketed into a uniform grid instead, and a
 * pair is tested only in the one cell that holds the corner of the two
 * bounding boxes' overlap, so each crossing is still found exactly once.
 */
export function wireCrossingCuts(
  renders: Iterable<{ wireId: string; path: readonly (readonly [number, number])[] }>,
  nodeOf: (wireId: string) => string | undefined,
): Map<string, WireCuts> {
  interface Seg {
    wireId: string;
    node: string;
    i: number;
    a: Pt;
    b: Pt;
    x0: number;
    y0: number;
    x1: number;
    y1: number;
  }
  const cells = new Map<number, Seg[]>();
  const key = (cx: number, cy: number) => cx * 73856093 + cy * 19349663;
  const cell = (v: number) => Math.floor(v / CELL);
  const cuts = new Map<string, WireCuts>();

  const add = (under: Seg, pt: Pt) => {
    let bySeg = cuts.get(under.wireId);
    if (!bySeg) {
      bySeg = new Map();
      cuts.set(under.wireId, bySeg);
    }
    const arr = bySeg.get(under.i);
    if (arr) arr.push(pt);
    else bySeg.set(under.i, [pt]);
  };

  for (const r of renders) {
    if (r.path.length < 2) continue;
    // A wire outside every node cannot be "a different node": never gapped.
    const node = nodeOf(r.wireId);
    if (!node) continue;
    for (let i = 0; i < r.path.length - 1; i++) {
      const a = r.path[i] as Pt;
      const b = r.path[i + 1] as Pt;
      const s: Seg = {
        wireId: r.wireId,
        node,
        i,
        a,
        b,
        x0: Math.min(a[0], b[0]),
        y0: Math.min(a[1], b[1]),
        x1: Math.max(a[0], b[0]),
        y1: Math.max(a[1], b[1]),
      };
      const cx0 = cell(s.x0);
      const cx1 = cell(s.x1);
      const cy0 = cell(s.y0);
      const cy1 = cell(s.y1);
      for (let cx = cx0; cx <= cx1; cx++) {
        for (let cy = cy0; cy <= cy1; cy++) {
          const k = key(cx, cy);
          const bucket = cells.get(k);
          if (!bucket) {
            cells.set(k, [s]);
            continue;
          }
          for (const o of bucket) {
            if (o.wireId === s.wireId || o.node === s.node) continue;
            // Bounding boxes must overlap, and this must be the cell that owns
            // the overlap's top-left corner (so the pair is tested once).
            const ox = Math.max(o.x0, s.x0);
            const oy = Math.max(o.y0, s.y0);
            if (ox > Math.min(o.x1, s.x1) || oy > Math.min(o.y1, s.y1)) continue;
            if (cell(ox) !== cx || cell(oy) !== cy) continue;
            const pt = crossPoint(o.a, o.b, s.a, s.b);
            if (pt) add(o.wireId < s.wireId ? o : s, pt);
          }
          bucket.push(s);
        }
      }
    }
  }
  return cuts;
}
