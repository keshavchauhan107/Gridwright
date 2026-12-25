/**
 * Large rendered feeders (thousands of placed devices with explicit wire
 * paths) must load and drag without the compiler doing layout or routing
 * work. Prints the timings (`npm run sld:test:core`); the assertions are
 * generous ceilings that catch an accidental O(n²), not a benchmark.
 */

import { describe, expect, it } from 'vitest';
import { compile } from '../../../src/lib/core/compiler';
import { largeDiagram } from '../../../src/lib/core/fixtures/large-diagram';
import { createEditorStore } from '../../../src/lib/core/store';
import { crossPoint, wireCrossingCuts, type Pt } from '../../../src/lib/ui/canvas/layers/wire-crossings';

function time<T>(fn: () => T): [T, number] {
  const t0 = performance.now();
  const out = fn();
  return [out, performance.now() - t0];
}

/** Best of `n` runs, in ms. */
function best(n: number, fn: () => unknown): number {
  let min = Infinity;
  for (let i = 0; i < n; i++) min = Math.min(min, time(fn)[1]);
  return min;
}

describe('3000-element document', () => {
  const diagram = largeDiagram();

  it('has the expected size and nothing to lay out or route', () => {
    expect(diagram.elements).toHaveLength(3000);
    expect(diagram.wires).toHaveLength(3000);
    const m = compile(diagram);
    expect(m.diagnostics.filter((d) => d.severity === 'error')).toEqual([]);
    expect(m.wireRenders.size).toBe(3000);
    // every wire is drawn from its stored path, none from the auto-router
    for (const r of m.wireRenders.values()) expect(r.userEdited).toBe(true);
    // every placement is the stored one
    for (const e of diagram.elements) expect(m.layout.get(e.id)!.at).toEqual(diagram.layout![e.id].at);
  });

  it('loads, drags and computes crossings within budget', () => {
    const tCompile = best(5, () => compile(diagram));
    const store = createEditorStore();
    const tLoad = best(3, () => store.getState().setDiagram(diagram));

    const id = diagram.elements[1500].id;
    // One drag: SelectTool previews by writing DOM transforms (no store work)
    // and commits a single `moveElements` on pointer-up — one dispatch, one
    // recompile, one undo entry. Time that commit, averaged over several drags.
    const steps = 10;
    const [, tDrag] = time(() => {
      for (let i = 0; i < steps; i++) store.getState().moveElements(new Map([[id, [10, 0]]]));
    });
    expect(store.getState().past).toHaveLength(steps);
    expect(store.getState().diagram.layout![id].at[0]).toBe(diagram.layout![id].at[0] + 10 * steps);

    const model = store.getState().internal;
    const nodeOfWire = new Map<string, string>();
    for (const w of store.getState().diagram.wires ?? []) {
      const n = model.terminalToNode.get(w.ends[0]);
      if (n) nodeOfWire.set(w.id, n);
    }
    const renders = Array.from(model.wireRenders.values());
    const tCross = best(5, () => wireCrossingCuts(renders, (id) => nodeOfWire.get(id)));

    // The original's all-pairs search, for the record and as the oracle.
    const naive = () => {
      const segs: { w: string; n?: string; a: Pt; b: Pt }[] = [];
      for (const r of renders) {
        for (let i = 0; i < r.path.length - 1; i++) {
          segs.push({ w: r.wireId, n: nodeOfWire.get(r.wireId), a: r.path[i] as Pt, b: r.path[i + 1] as Pt });
        }
      }
      let found = 0;
      for (let x = 0; x < segs.length; x++) {
        for (let y = x + 1; y < segs.length; y++) {
          const s1 = segs[x];
          const s2 = segs[y];
          if (s1.w === s2.w || !(s1.n && s2.n && s1.n !== s2.n)) continue;
          if (crossPoint(s1.a, s1.b, s2.a, s2.b)) found++;
        }
      }
      return found;
    };
    const [naiveCount, tNaive] = time(naive);
    let indexed = 0;
    for (const bySeg of wireCrossingCuts(renders, (id) => nodeOfWire.get(id)).values()) {
      for (const pts of bySeg.values()) indexed += pts.length;
    }
    expect(indexed).toBe(naiveCount);

    // eslint-disable-next-line no-console
    console.log(
      `[perf] 3000 elements / 3000 wires: compile ${tCompile.toFixed(1)} ms, ` +
        `setDiagram ${tLoad.toFixed(1)} ms, drag commit ${(tDrag / steps).toFixed(1)} ms ` +
        `(${steps} drags ${tDrag.toFixed(0)} ms), wire crossings ${tCross.toFixed(1)} ms ` +
        `(all-pairs search it replaces: ${tNaive.toFixed(0)} ms, ${naiveCount} crossings)`,
    );
    expect(tCompile).toBeLessThan(2000);
    expect(tLoad).toBeLessThan(2000);
    expect(tDrag / steps).toBeLessThan(2000);
    expect(tCross).toBeLessThan(200);
  }, 60_000); // the full suite runs files in parallel: timings (and the run) are slower there
});
