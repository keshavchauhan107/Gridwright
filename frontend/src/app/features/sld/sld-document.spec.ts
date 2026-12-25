import { describe, expect, it } from 'vitest';
import type { DiagramFile } from 'ngx-sldeditor';

import type { SldSaveResult } from '../../core/models';
import {
  DEVICE_OF_KIND,
  KIND_OF_DEVICE,
  deviceOfRef,
  failureOfSave,
  hiddenKindsFor,
  idOfRef,
  idsOfRefs,
  outcomeOfSave,
  parseRef,
  refOfDevice,
  refOfId,
  remapSelection,
  roleOf,
  underlayOf,
} from './sld-document';

const doc = (): DiagramFile => ({
  version: '1',
  meta: { title: 'FDR-12', gridplan: { feeder_code: 'FDR-12', revision: 7, source: 'auto' } },
  elements: [
    { id: 'breaker_CB12', kind: 'breaker', name: 'CB12', ref: 'breaker:CB12', equipment: { type: 'breaker', id: '11KV_630A' } },
    { id: 'source_S', kind: 'grid-source', ref: 'source:S' },
    { id: 'ct_1', kind: 'ct' },
    { id: 'B1', kind: 'breaker' },
  ],
  buses: [{ id: 'bus_N4', ref: 'node:N4', layout: { at: [0, 0], span: 200 } }],
  junctions: [{ id: 'j_N7', ref: 'node:N7', layout: { at: [0, 100] } }],
  wires: [
    { id: 'w_a', ends: ['bus_N4', 'breaker_CB12.t1'], ref: 'section:S12' },
    { id: 'w_b', ends: ['breaker_CB12.t2', 'j_N7'], ref: 'section:S12' },
  ],
  layout: {},
});

describe('refs', () => {
  it('parses device, source, node and section refs; ids may contain colons', () => {
    expect(parseRef('breaker:CB12')).toEqual({ kind: 'device', type: 'breaker', id: 'CB12' });
    expect(parseRef('transformer:FDR:DT-1')).toEqual({ kind: 'device', type: 'transformer', id: 'FDR:DT-1' });
    expect(parseRef('node:N4')?.kind).toBe('node');
    expect(parseRef('section:S1')?.kind).toBe('section');
    expect(parseRef('source:S')?.kind).toBe('source');
    expect(parseRef('')).toBeNull();
    expect(parseRef('nocolon')).toBeNull();
    expect(parseRef(':x')).toBeNull();
  });

  it('maps only device refs to the store selection', () => {
    expect(deviceOfRef('breaker:CB12')).toEqual({ type: 'breaker', id: 'CB12' });
    expect(deviceOfRef('node:N4')).toBeNull();
    expect(deviceOfRef('section:S12')).toBeNull();
    expect(deviceOfRef('source:S')).toBeNull();
    expect(deviceOfRef(undefined)).toBeNull();
    expect(refOfDevice({ type: 'fuse', id: 'F1' })).toBe('fuse:F1');
  });

  it('finds drawn items by ref and refs by id (ref -> selection)', () => {
    const d = doc();
    expect(idOfRef(d, 'breaker:CB12')).toBe('breaker_CB12');
    expect(idOfRef(d, 'node:N4')).toBe('bus_N4');
    expect(idOfRef(d, 'node:N7')).toBe('j_N7');
    expect(idOfRef(d, 'breaker:nope')).toBeNull();
    expect(refOfId(d, 'breaker_CB12')).toBe('breaker:CB12');
    expect(refOfId(d, 'w_b')).toBe('section:S12');
    expect(refOfId(d, 'ct_1')).toBeNull();
    // a section is drawn by several wires: all of them are highlighted
    expect(idsOfRefs(d, ['section:S12', 'node:N4'])).toEqual(['bus_N4', 'w_a', 'w_b']);
    expect(idsOfRefs(d, [])).toEqual([]);
  });

  it('keeps the selection across a re-rendered document', () => {
    const before = doc();
    const after: DiagramFile = {
      ...doc(),
      // the backend renamed the ids (e.g. a unique suffix) and gave the new breaker a ref
      elements: [
        { id: 'breaker_CB12_2', kind: 'breaker', ref: 'breaker:CB12' },
        { id: 'breaker_B1', kind: 'breaker', ref: 'breaker:B1' },
        { id: 'ct_1', kind: 'ct' },
      ],
    };
    expect(remapSelection(before, after, ['breaker_CB12', 'ct_1', 'bus_N4'])).toEqual(['breaker_CB12_2', 'ct_1', 'bus_N4']);
    // an un-ref'd item whose id is gone is dropped
    expect(remapSelection(before, after, ['B1'])).toEqual([]);
  });
});

describe('symbols and devices', () => {
  it('the two tables of the contract agree', () => {
    for (const [type, kind] of Object.entries(KIND_OF_DEVICE)) expect(DEVICE_OF_KIND[kind]).toBe(type);
    expect(DEVICE_OF_KIND['disconnector']).toBe('switch');
    expect(DEVICE_OF_KIND['generator']).toBe('spot_load');
    expect(DEVICE_OF_KIND['ct']).toBeUndefined();
  });

  it('tells devices, new devices and drawing-only symbols apart', () => {
    expect(roleOf({ kind: 'breaker', ref: 'breaker:CB12' })).toEqual({ role: 'device', type: 'breaker', id: 'CB12' });
    expect(roleOf({ kind: 'grid-source', ref: 'source:S' })).toEqual({ role: 'source', id: 'S' });
    expect(roleOf({ kind: 'recloser' })).toEqual({ role: 'new', type: 'recloser' });
    expect(roleOf({ kind: 'ct' })).toEqual({ role: 'drawing' });
    expect(roleOf({ kind: 'voltmeter' })).toEqual({ role: 'drawing' });
  });

  it('the palette keeps mapped kinds and drawing-only measurement / protection / grounding symbols', () => {
    const lib = [
      { id: 'breaker', category: 'switching' },
      { id: 'breaker-3p', category: 'switching', diagramTypes: ['circuit'] },
      { id: 'selector-switch', category: 'switching' },
      { id: 'recloser', category: 'protection', diagramTypes: ['sld'] },
      { id: 'overcurrent-relay', category: 'protection', diagramTypes: ['sld'] },
      { id: 'rcd-4p', category: 'protection', diagramTypes: ['circuit'] },
      { id: 'voltmeter', category: 'measurement' },
      { id: 'ct', category: 'instrument-transformer' },
      { id: 'ngr', category: 'grounding', diagramTypes: ['sld'] },
      { id: 'earth', category: 'busbar' },
      { id: 'terminal', category: 'busbar' },
      { id: 'contactor', category: 'motor-control' },
      { id: 'relay-coil', category: 'control' },
      { id: 'resistor', category: 'passive' },
      { id: 'pv', category: 'renewable' },
      { id: 'generator', category: 'source' },
      { id: 'ups', category: 'source' },
    ];
    expect(hiddenKindsFor(lib).sort()).toEqual(
      ['breaker-3p', 'contactor', 'rcd-4p', 'relay-coil', 'resistor', 'selector-switch', 'terminal', 'ups'].sort(),
    );
  });
});

describe('save results', () => {
  const result = (over: Partial<SldSaveResult> = {}): SldSaveResult => ({
    feeder_code: 'FDR-12', revision: 8, diagram: doc(), network_changed: false, commands: 0, summary: [], ...over,
  });

  it('a geometry-only save keeps the editor document and history', () => {
    const sent = doc();
    const o = outcomeOfSave(sent, sent, result());
    expect(o).toEqual({ revision: 8, replaceWith: null, stillDirty: false, networkChanged: false, notice: null });
  });

  it('a geometry-only save with edits made meanwhile saves again', () => {
    const sent = doc();
    const o = outcomeOfSave(sent, { ...sent }, result());
    expect(o.replaceWith).toBeNull();
    expect(o.stillDirty).toBe(true);
  });

  it('a save that changed the network replaces the document with the re-rendered one and refreshes', () => {
    const sent = doc();
    const rendered = { ...doc(), elements: [...doc().elements, { id: 'fuse_F9', kind: 'fuse', ref: 'fuse:F9' }] };
    const o = outcomeOfSave(sent, sent, result({ network_changed: true, commands: 2, summary: ['Added fuse F9', 'Added section S9'], diagram: rendered }));
    expect(o.replaceWith).toBe(rendered);
    expect(o.networkChanged).toBe(true);
    expect(o.stillDirty).toBe(false);
    expect(o.notice).toBe('Added fuse F9; Added section S9');
  });

  it('says so when edits made during a network-changing save are dropped', () => {
    const sent = doc();
    const o = outcomeOfSave(sent, { ...sent }, result({ network_changed: true, commands: 1 }));
    expect(o.notice).toContain('1 network change applied');
    expect(o.notice).toContain('not kept');
  });

  it('classifies failures', () => {
    expect(failureOfSave({ status: 409, error: { detail: 'stale revision 7 (now 9)' } })).toEqual({ kind: 'conflict', message: 'stale revision 7 (now 9)' });
    expect(failureOfSave({ status: 422, error: { detail: ['Wire w1 has a free end', 'Symbol X is not connected'] } })).toEqual({
      kind: 'invalid', messages: ['Wire w1 has a free end', 'Symbol X is not connected'],
    });
    expect(failureOfSave({ status: 422, error: { detail: { messages: ['bad'] } } })).toEqual({ kind: 'invalid', messages: ['bad'] });
    expect(failureOfSave({ status: 422, error: { detail: [{ msg: 'field required', loc: ['body'] }] } })).toEqual({ kind: 'invalid', messages: ['field required'] });
    expect(failureOfSave({ status: 422 })).toEqual({ kind: 'invalid', messages: ['The diagram cannot be mapped to the network'] });
    expect(failureOfSave({ status: 500 })).toEqual({ kind: 'error', message: 'The diagram could not be saved' });
  });

  it('resolves the underlay of a sketch proposal', () => {
    const d: DiagramFile = { ...doc(), meta: { gridplan: { underlay: { kind: 'image', href: 'x.jpg', width: 10, height: 5, at: [0, 0], scale: 0.5, opacity: 0.35 } } } };
    expect(underlayOf(d, (h) => `/api/v1/files/${h}`, 0.45)).toMatchObject({ href: '/api/v1/files/x.jpg', opacity: 0.45, scale: 0.5 });
    expect(underlayOf(doc(), (h) => h)).toBeNull();
  });
});
