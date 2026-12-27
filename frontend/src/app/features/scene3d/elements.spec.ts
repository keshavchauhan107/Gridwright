import type { FeatureCollection, GeoFeature, StudyOverlay } from '../../core/models';
import { boundsOf, colourAt, deviceOf, elementOf, featuresOf, linear, nearestOn, rowsOf, studyColours, titleOf } from './elements';

const line = (id: string, devices: string[], points: number[][], feeder = 'RVS-01'): GeoFeature =>
  ({ type: 'Feature', id: `section:${id}`, geometry: { type: 'LineString', coordinates: points },
    properties: { layer: 'section', id, feeder, devices } }) as unknown as GeoFeature;
const point = (uid: string, at: number[]): GeoFeature =>
  ({ type: 'Feature', id: uid, geometry: { type: 'Point', coordinates: at },
    properties: { layer: 'device', id: uid.split(':')[1], feeder: 'RVS-01' } }) as unknown as GeoFeature;

const map: FeatureCollection = {
  type: 'FeatureCollection', bbox: null, properties: {},
  features: [
    line('S1', ['switch:SW1', 'overhead_line:L1'], [[-50, -20], [-49.999, -20]]),
    line('S2', ['cable:C2'], [[-49.999, -20], [-49.998, -20.001]]),
    line('S9', ['overhead_line:L9'], [[-49.9, -20], [-49.8, -20]], 'RVS-02'),
    point('transformer:T1', [-49.998, -20.001]),
  ],
};

describe('elements of the scene and of the app', () => {
  it('shows the conductor of a section, whatever stands on it', () => {
    expect(deviceOf({ kind: 'section', id: 'S1', feeder: 'RVS-01' }, map)).toEqual({ type: 'overhead_line', id: 'L1' });
    expect(deviceOf({ kind: 'section', id: 'S2', feeder: 'RVS-01' }, map)).toEqual({ type: 'cable', id: 'C2' });
    expect(deviceOf({ kind: 'section', id: 'S404', feeder: 'RVS-01' }, map)).toBeNull();
  });

  it('takes devices as they are, also with a colon in their id', () => {
    expect(deviceOf({ kind: 'device', id: 'transformer:T1', feeder: 'RVS-01' }, map)).toEqual({ type: 'transformer', id: 'T1' });
    expect(deviceOf({ kind: 'device', id: 'switch:A:1', feeder: 'RVS-01' }, map)).toEqual({ type: 'switch', id: 'A:1' });
  });

  it('has no properties for poles and low-voltage lines', () => {
    for (const kind of ['structure', 'support', 'lv_segment']) expect(deviceOf({ kind, id: 'X', feeder: '' }, map)).toBeNull();
  });

  it('finds the way back from a selected device', () => {
    expect(elementOf({ type: 'overhead_line', id: 'L1' }, 'RVS-01', map)).toEqual({ kind: 'section', id: 'S1', feeder: 'RVS-01' });
    expect(elementOf({ type: 'transformer', id: 'T1' }, 'RVS-01', map)).toEqual({ kind: 'device', id: 'transformer:T1', feeder: 'RVS-01' });
  });

  it('finds what findings and agents name, and where it is', () => {
    const found = featuresOf(['section:S2', 'transformer:T1', 'node:N404'], map);
    expect(found.map((f) => f.id)).toEqual(['section:S2', 'transformer:T1']);
    expect(boundsOf(found)).toEqual([-49.999, -20.001, -49.998, -20]);
    expect(boundsOf([])).toBeNull();
  });

  it('opens at the nearest line of the shown feeders only', () => {
    expect(nearestOn(map, new Set(['RVS-01']), [-49.9, -20])).toEqual([-49.998, -20.001]);
    expect(nearestOn(map, new Set(['RVS-02']), [-50, -20])).toEqual([-49.9, -20]);
    expect(nearestOn(map, new Set(['RVS-03']), [-50, -20])).toBeNull();
    expect(nearestOn(null, new Set(['RVS-01']), [-50, -20])).toBeNull();
  });

  it('names elements for people', () => {
    expect(titleOf({ kind: 'device', id: 'instrument_transformer:IT-1', feeder: 'RVS-01' })).toEqual({ kind: 'Instrument transformer', id: 'IT-1' });
    expect(titleOf({ kind: 'structure', id: 'P-7', feeder: '' })).toEqual({ kind: 'Pole', id: 'P-7' });
    expect(titleOf({ kind: 'structure', id: 'P-8', feeder: '' }, { shape: 'lattice' })).toEqual({ kind: 'Tower', id: 'P-8' });
    expect(titleOf({ kind: 'support', id: 'n:12', feeder: 'RVS-01' })).toEqual({ kind: 'Pole (not in the data)', id: '' });
    expect(titleOf({ kind: 'support', id: 'n:13', feeder: '' }, { shape: 'portal' })).toEqual({ kind: 'Portal (not in the data)', id: '' });
  });

  it('names what stands in a substation by its record', () => {
    const e = { kind: 'substation_equipment', id: 'RVS-52-1', feeder: '' };
    expect(titleOf(e, { what: 'breaker', name: '52-1' })).toEqual({ kind: 'Breaker', id: '52-1' });
    expect(titleOf(e, { what: 'capacitor_bank', name: null })).toEqual({ kind: 'Capacitor bank', id: 'RVS-52-1' });
    expect(titleOf(e)).toEqual({ kind: 'Substation equipment', id: 'RVS-52-1' });
    expect(titleOf({ kind: 'power_transformer', id: 'T1', feeder: '' })).toEqual({ kind: 'Power transformer', id: 'T1' });
  });

  it('lists the measures that are known, with their units', () => {
    expect(rowsOf({ spans: 3, span_m: 41.5, arrangement: 'compact', size_m: [1.2, 0.8, 0.6], length_m: null, assumed: true })).toEqual([
      { label: 'Longest span', value: '41.5 m' },
      { label: 'Spans', value: '3' },
      { label: 'Arrangement', value: 'Covered, on spacers' },
      { label: 'Height × length × width', value: '1.2 × 0.8 × 0.6 m' },
    ]);
    expect(rowsOf({ in_ground_m: 0 })).toEqual([{ label: 'Of it in the ground', value: '0 m' }]);
    expect(rowsOf({ what: 'breaker', nominal_kv: 138, state: 'open', rated_current_a: 1250 })).toEqual([
      { label: 'Voltage', value: '138 kV' }, { label: 'State', value: 'Open' }, { label: 'Rated current', value: '1250 A' },
    ]);
  });
});

describe('colours of a study', () => {
  const overlay = (values: StudyOverlay['values'], stops: [number, string][] = [[0, '#000000'], [100, '#ffffff']]): StudyOverlay =>
    ({ study_id: 's', name: 'loading', feeder: 'RVS-01', legend: { kind: 'sequential', unit: '%', stops }, values });

  it('mixes between the stops of the legend, and stays at its ends', () => {
    expect(colourAt(-5, [[0, '#ff0000'], [1, '#0000ff']])).toBe('#ff0000');
    expect(colourAt(9, [[0, '#ff0000'], [1, '#0000ff']])).toBe('#0000ff');
    expect(colourAt(50, [[0, '#000000'], [100, '#ffffff']])).toBe('#808080');
  });

  it('draws with linear light', () => {
    expect(linear('#808080')[0]).toBeCloseTo(0.2159, 3);
    expect(linear('#0a0a0a')[1]).toBeCloseTo(10 / 255 / 12.92, 6);
  });

  it('is given to sections and devices, not to nodes', () => {
    const found = studyColours(overlay([
      { id: 'section:S1', value: 100 }, { id: 'transformer:T1', value: 0 }, { id: 'node:N1', value: 50 }, { id: 'section:S2', value: NaN },
    ]));
    expect([...found.keys()]).toEqual(['section/RVS-01/S1', 'device/RVS-01/transformer:T1']);
    expect(found.get('section/RVS-01/S1')).toEqual([1, 1, 1]);
  });

  it('is nothing without a study', () => {
    expect(studyColours(null).size).toBe(0);
    expect(studyColours(overlay([{ id: 'section:S1', value: 1 }], [])).size).toBe(0);
  });
});
