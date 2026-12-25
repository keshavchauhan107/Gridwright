/**
 * Dropping a series symbol onto a wire inserts it into the wire
 * (ngx-sldeditor addition): "put a breaker on this line" must produce a
 * breaker in series in that conductor, not a symbol floating over it.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.hoisted(() => {
  const mem = new Map<string, string>();
  (globalThis as { localStorage?: Storage }).localStorage = {
    get length() {
      return mem.size;
    },
    key: (i: number) => [...mem.keys()][i] ?? null,
    getItem: (k: string) => mem.get(k) ?? null,
    setItem: (k: string, v: string) => {
      mem.set(k, v);
    },
    removeItem: (k: string) => {
      mem.delete(k);
    },
    clear: () => {
      mem.clear();
    },
  } as Storage;
});

import { dropElement } from '../../../src/lib/core/canvas/drop-on-bus';
import { insertIntoWire, seriesPins } from '../../../src/lib/core/canvas/drop-on-wire';
import { libraryById } from '../../../src/lib/core/element-library';
import { transformPoint } from '../../../src/lib/core/compiler/transforms';
import { useEditorStore } from '../../../src/lib/core/store';
import type { DiagramFile } from '../../../src/lib/core/model';

/** Bus B1 at y=0, load L1 hanging at y=300, one vertical wire with a manual path and a network ref. */
function feeder(path = true): DiagramFile {
  return {
    version: '1',
    elements: [{ id: 'L1', kind: 'load', ref: 'spot_load:L1' }],
    buses: [{ id: 'B1', ref: 'node:N1', layout: { at: [100, 0], span: 200 } }],
    wires: [
      {
        id: 'w_host',
        ends: ['B1', 'L1.t_top'],
        ref: 'section:S1',
        label: 'S1',
        ...(path ? { path: [[100, 0], [100, 280]] as [number, number][] } : {}),
      },
    ],
    layout: { L1: { at: [100, 300] } },
  };
}

function pinOf(id: string, pin: string): [number, number] {
  const d = useEditorStore.getState().diagram;
  const el = d.elements.find((e) => e.id === id)!;
  const t = libraryById[el.kind].terminals.find((x) => x.id === pin)!;
  const p = d.layout![id];
  return transformPoint([t.x, t.y], { at: p.at, rot: p.rot ?? 0, mirror: !!p.mirror, scale: p.scale });
}

describe('drop a series symbol onto a wire', () => {
  beforeEach(() => useEditorStore.getState().setDiagram(feeder()));

  it('every mapped series kind has two pins on one vertical line', () => {
    for (const k of ['breaker', 'load-switch', 'disconnector', 'fuse', 'recloser', 'sectionalizer', 'voltage-regulator', 'transformer-2w']) {
      expect(seriesPins(libraryById[k]), k).not.toBeNull();
    }
    expect(seriesPins(libraryById['load'])).toBeNull();
  });

  it('cuts the wire and wires each half to the pin on its side', () => {
    const { newElementId: id } = dropElement('breaker', [103, 150]);
    const d = useEditorStore.getState().diagram;
    expect(d.wires!.map((w) => w.ends)).toEqual(
      expect.arrayContaining([
        ['B1', `${id}.t1`],
        [`${id}.t2`, 'L1.t_top'],
      ]),
    );
    expect(d.wires).toHaveLength(2);
    // both halves stay the same conductor
    for (const w of d.wires!) {
      expect(w.ref).toBe('section:S1');
      expect(w.label).toBe('S1');
    }
    // the pins sit on the old wire line, and the split paths end on them
    const t1 = pinOf(id, 't1');
    const t2 = pinOf(id, 't2');
    expect(t1[0]).toBe(100);
    expect(t2[0]).toBe(100);
    const up = d.wires!.find((w) => w.ends[1] === `${id}.t1`)!;
    const down = d.wires!.find((w) => w.ends[0] === `${id}.t2`)!;
    expect(up.path![up.path!.length - 1]).toEqual(t1);
    expect(down.path![0]).toEqual(t2);
    expect(up.path![0]).toEqual([100, 0]);
    expect(down.path![down.path!.length - 1]).toEqual([100, 280]);
    // copies of a ref'd element would drop `ref`; a new symbol simply has none
    expect(d.elements.find((e) => e.id === id)!.ref).toBeUndefined();
  });

  it('is one undo step', () => {
    dropElement('fuse', [100, 140]);
    expect(useEditorStore.getState().diagram.wires).toHaveLength(2);
    useEditorStore.getState().undo();
    const d = useEditorStore.getState().diagram;
    expect(d.wires!.map((w) => w.id)).toEqual(['w_host']);
    expect(d.elements.map((e) => e.id)).toEqual(['L1']);
  });

  it('keeps an auto-routed wire auto-routed', () => {
    useEditorStore.getState().setDiagram(feeder(false));
    const hit = insertIntoWire('breaker', [100, 150]);
    expect(hit).not.toBeNull();
    for (const w of useEditorStore.getState().diagram.wires!) expect(w.path).toBeUndefined();
  });

  it('turns the symbol along a horizontal wire', () => {
    useEditorStore.getState().setDiagram({
      version: '1',
      elements: [],
      junctions: [
        { id: 'J1', layout: { at: [0, 100] } },
        { id: 'J2', layout: { at: [300, 100] } },
      ],
      wires: [{ id: 'w_h', ends: ['J1', 'J2'], path: [[0, 100], [300, 100]] }],
    });
    const { newElementId: id } = dropElement('breaker', [150, 104]);
    expect(useEditorStore.getState().diagram.layout![id].rot).toBe(270);
    const t1 = pinOf(id, 't1');
    const t2 = pinOf(id, 't2');
    expect(t1[1]).toBe(100);
    expect(t2[1]).toBe(100);
    expect(t1[0]).toBeLessThan(t2[0]);
  });

  it('leaves a drop away from any wire to the normal placement', () => {
    expect(insertIntoWire('breaker', [400, 150])).toBeNull();
    expect(useEditorStore.getState().diagram.wires).toHaveLength(1);
  });
});
