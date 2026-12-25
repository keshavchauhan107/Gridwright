/**
 * `wireCrossingCuts` (spatial-hash crossing search, port addition) must find
 * exactly what the original's all-pairs search found: every crossing of two
 * wires of different nodes, once, with the cut on the smaller wire id.
 */

import { describe, expect, it } from 'vitest';
import { crossPoint, wireCrossingCuts, type Pt } from '../../../src/lib/ui/canvas/layers/wire-crossings';

type R = { wireId: string; path: Pt[] };

function naive(renders: R[], nodeOf: (id: string) => string | undefined) {
  const segs: { w: string; n?: string; i: number; a: Pt; b: Pt }[] = [];
  for (const r of renders) {
    for (let i = 0; i < r.path.length - 1; i++) segs.push({ w: r.wireId, n: nodeOf(r.wireId), i, a: r.path[i], b: r.path[i + 1] });
  }
  const out = new Map<string, Map<number, Pt[]>>();
  for (let x = 0; x < segs.length; x++) {
    for (let y = x + 1; y < segs.length; y++) {
      const s1 = segs[x];
      const s2 = segs[y];
      if (s1.w === s2.w || !(s1.n && s2.n && s1.n !== s2.n)) continue;
      const pt = crossPoint(s1.a, s1.b, s2.a, s2.b);
      if (!pt) continue;
      const u = s1.w < s2.w ? s1 : s2;
      const by = out.get(u.w) ?? new Map<number, Pt[]>();
      out.set(u.w, by);
      by.set(u.i, [...(by.get(u.i) ?? []), pt]);
    }
  }
  return out;
}

/** Canonical form: wire → segment → sorted points. */
const canon = (m: Map<string, Map<number, Pt[]>>) =>
  [...m]
    .sort((a, b) => (a[0] < b[0] ? -1 : 1))
    .map(([w, by]) => [
      w,
      [...by].sort((a, b) => a[0] - b[0]).map(([i, pts]) => [i, pts.map((p) => p.map((v) => Math.round(v * 1e6) / 1e6)).sort()]),
    ]);

describe('wireCrossingCuts', () => {
  it('cuts the under wire of a simple cross, and nothing for the same node', () => {
    const renders: R[] = [
      { wireId: 'a', path: [[0, 50], [100, 50]] },
      { wireId: 'b', path: [[50, 0], [50, 100]] },
      { wireId: 'c', path: [[20, 0], [20, 100]] },
    ];
    const node = (id: string) => (id === 'c' ? 'n1' : id === 'a' ? 'n1' : 'n2');
    const cuts = wireCrossingCuts(renders, node);
    expect(canon(cuts)).toEqual([['a', [[0, [[50, 50]]]]]]);
  });

  it('a wire without a node is never gapped', () => {
    const renders: R[] = [
      { wireId: 'a', path: [[0, 50], [100, 50]] },
      { wireId: 'b', path: [[50, 0], [50, 100]] },
    ];
    expect(wireCrossingCuts(renders, (id) => (id === 'a' ? 'n1' : undefined)).size).toBe(0);
  });

  it('matches the all-pairs search on random orthogonal wiring across many cells', () => {
    let seed = 7;
    const rnd = () => ((seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff);
    const renders: R[] = [];
    for (let k = 0; k < 400; k++) {
      const path: Pt[] = [[Math.round(rnd() * 2000), Math.round(rnd() * 2000)]];
      for (let s = 0; s < 3; s++) {
        const [x, y] = path[path.length - 1];
        path.push(s % 2 ? [x, Math.round(rnd() * 2000)] : [Math.round(rnd() * 2000), y]);
      }
      renders.push({ wireId: `w${String(k).padStart(3, '0')}`, path });
    }
    const node = (id: string) => `n${Number(id.slice(1)) % 37}`;
    const expected = naive(renders, node);
    expect(expected.size).toBeGreaterThan(50);
    expect(canon(wireCrossingCuts(renders, node))).toEqual(canon(expected));
  });
});
