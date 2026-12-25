/**
 * Host extension fields (`ref`, `equipment`, `meta.gridplan`) — not in the
 * React original. The editor never interprets them; the contract is:
 *
 *   - every edit keeps them (store actions spread the object they change);
 *   - a copy drops `ref` (a pasted item is a new thing in the host's model)
 *     but keeps `equipment` (it is the same type of equipment);
 *   - undo / redo and a JSON round trip keep them.
 */

import { beforeEach, describe, expect, it } from 'vitest';
import { createEditorStore } from '../../../src/lib/core/store';
import type { DiagramFile } from '../../../src/lib/core/model';

const doc = (): DiagramFile => ({
  version: '1',
  meta: {
    title: 'FDR-12',
    gridplan: {
      format: 'gridplan.sld',
      format_version: '2.0.0',
      feeder_code: 'FDR-12',
      revision: 7,
      source: 'auto',
    },
  },
  elements: [
    {
      id: 'breaker_CB12',
      kind: 'breaker',
      name: 'CB12',
      ref: 'breaker:CB12',
      equipment: { type: 'breaker', id: '11KV_3P_630A' },
      state: { open: false },
      params: { In: 630 },
    },
    { id: 'load_L1', kind: 'load', name: 'L1', ref: 'spot_load:L1', equipment: null },
  ],
  buses: [{ id: 'bus_N4', ref: 'node:N4', name: 'N4', layout: { at: [200, 100], span: 320 } }],
  junctions: [{ id: 'j_N7', ref: 'node:N7', layout: { at: [200, 240] } }],
  wires: [
    { id: 'w_a', ends: ['bus_N4', 'breaker_CB12.t1'], ref: 'section:S12', path: [[200, 100], [200, 140]] },
    { id: 'w_b', ends: ['breaker_CB12.t2', 'j_N7'], ref: 'section:S12', path: [[200, 180], [200, 240]] },
    { id: 'w_c', ends: ['j_N7', 'load_L1.t_top'], ref: 'section:S13', path: [[200, 240], [200, 280]] },
  ],
  layout: { breaker_CB12: { at: [200, 160] }, load_L1: { at: [200, 300] } },
});

let store: ReturnType<typeof createEditorStore>;
const s = () => store.getState();
const el = (id: string) => s().diagram.elements.find((e) => e.id === id)!;

beforeEach(() => {
  store = createEditorStore();
  s().setDiagram(doc());
});

describe('host refs survive edits', () => {
  it('setDiagram keeps ref, equipment and meta.gridplan verbatim', () => {
    expect(s().diagram).toEqual(doc());
  });

  it('rename, state, colour and label edits keep ref and equipment', () => {
    s().updateElement('breaker_CB12', { name: 'CB12-A' });
    s().updateElement('breaker_CB12', { state: { open: true } });
    s().updateElement('breaker_CB12', { color: 'red', labelHidden: true });
    expect(el('breaker_CB12')).toMatchObject({
      name: 'CB12-A',
      ref: 'breaker:CB12',
      equipment: { type: 'breaker', id: '11KV_3P_630A' },
      state: { open: true },
    });
  });

  it('move, rotate and mirror keep refs on elements, buses, junctions and wires', () => {
    s().moveElements(new Map([['breaker_CB12', [40, 0]], ['bus_N4', [0, -20]], ['j_N7', [10, 10]]]));
    s().setSelection(['breaker_CB12']);
    s().rotateSelection();
    s().mirrorSelection();
    const d = s().diagram;
    expect(el('breaker_CB12').ref).toBe('breaker:CB12');
    expect(d.buses![0].ref).toBe('node:N4');
    expect(d.junctions![0].ref).toBe('node:N7');
    expect(d.wires!.map((w) => w.ref)).toEqual(['section:S12', 'section:S12', 'section:S13']);
    expect(d.meta?.gridplan?.revision).toBe(7);
  });

  it('wire label, colour and route edits keep the wire ref', () => {
    s().updateWire('w_a', { label: 'L1', color: 'blue' });
    s().updateWirePath('w_a', [[200, 100], [220, 120], [200, 140]]);
    expect(s().diagram.wires!.find((w) => w.id === 'w_a')).toMatchObject({ ref: 'section:S12', label: 'L1' });
    s().updateWirePath('w_a', null);
    expect(s().diagram.wires!.find((w) => w.id === 'w_a')!.ref).toBe('section:S12');
  });

  it('bus and junction edits keep their refs', () => {
    s().updateBus('bus_N4', { span: 400 });
    s().updateJunction('j_N7', { name: 'T' });
    expect(s().diagram.buses![0]).toMatchObject({ ref: 'node:N4', layout: { span: 400 } });
    expect(s().diagram.junctions![0]).toMatchObject({ ref: 'node:N7', name: 'T' });
  });

  it('tapping a wire keeps the section ref on both halves', () => {
    s().connectWire({ onWire: 'w_c', at: [200, 260] }, { junctionAt: [260, 260] });
    const halves = s().diagram.wires!.filter((w) => w.ref === 'section:S13');
    expect(halves).toHaveLength(2);
    // the new branch is a new thing: no ref
    const fresh = s().diagram.wires!.filter((w) => !w.ref);
    expect(fresh).toHaveLength(1);
  });

  it('undo and redo restore refs', () => {
    s().setSelection(['breaker_CB12']);
    s().deleteSelection();
    expect(s().diagram.elements.some((e) => e.id === 'breaker_CB12')).toBe(false);
    s().undo();
    expect(el('breaker_CB12').ref).toBe('breaker:CB12');
    expect(s().diagram.wires!.find((w) => w.id === 'w_a')!.ref).toBe('section:S12');
    s().redo();
    s().undo();
    expect(s().diagram).toEqual(doc());
  });

  it('a JSON round trip is lossless', () => {
    const again = JSON.parse(JSON.stringify(s().diagram)) as DiagramFile;
    expect(again).toEqual(doc());
  });
});

describe('copies are new things', () => {
  it('paste drops ref on elements, buses, junctions and wires, and keeps equipment', () => {
    s().setSelection(['breaker_CB12', 'j_N7', 'bus_N4', 'load_L1']);
    s().copySelection();
    s().pasteClipboard();
    const d = s().diagram;
    const originals = new Set(doc().elements.map((e) => e.id));
    const pasted = d.elements.filter((e) => !originals.has(e.id));
    expect(pasted).toHaveLength(2);
    for (const e of pasted) expect(e.ref).toBeUndefined();
    expect(pasted.find((e) => e.kind === 'breaker')!.equipment).toEqual({ type: 'breaker', id: '11KV_3P_630A' });
    expect(pasted.find((e) => e.kind === 'breaker')!.name).toBe('CB12');

    const newBus = d.buses!.find((b) => b.id !== 'bus_N4')!;
    const newJunction = d.junctions!.find((j) => j.id !== 'j_N7')!;
    expect(newBus.ref).toBeUndefined();
    expect(newJunction.ref).toBeUndefined();

    const newWires = d.wires!.filter((w) => !['w_a', 'w_b', 'w_c'].includes(w.id));
    expect(newWires).toHaveLength(3);
    for (const w of newWires) expect(w.ref).toBeUndefined();

    // the originals are untouched
    expect(el('breaker_CB12').ref).toBe('breaker:CB12');
    expect(d.buses!.find((b) => b.id === 'bus_N4')!.ref).toBe('node:N4');
  });

  it('pasting twice never produces a second item with the same ref', () => {
    s().setSelection(['breaker_CB12']);
    s().copySelection();
    s().pasteClipboard();
    s().pasteClipboard();
    const refs = s().diagram.elements.map((e) => e.ref).filter(Boolean);
    expect(refs).toEqual(['breaker:CB12', 'spot_load:L1']);
  });

  it('cut and paste yields a new item without ref', () => {
    s().setSelection(['load_L1']);
    s().cutSelection();
    s().pasteClipboard();
    const loads = s().diagram.elements.filter((e) => e.kind === 'load');
    expect(loads).toHaveLength(1);
    expect(loads[0].ref).toBeUndefined();
  });
});
