import type { Feature, FeatureCollection } from 'geojson';

import { MAX_SLOT, STACK_SPACING, leaderImage, spreadStacked, stackIconOffset, stackTextOffset } from './map-stacking';

const dev = (id: string, type: string, x: number, y: number): Feature => ({
  type: 'Feature',
  geometry: { type: 'Point', coordinates: [x, y] },
  properties: { layer: 'device', id, type },
});
const slotOf = (fc: FeatureCollection, id: string, type: string) =>
  fc.features.find((f) => f.properties?.['id'] === id && f.properties?.['type'] === type)?.properties?.['slot'];
const leaders = (fc: FeatureCollection) => fc.features.filter((f) => f.properties?.['layer'] === 'leader');

describe('spreadStacked', () => {
  it('draws devices within 2 m as a drop from the line: switchgear on the line, the load at the bottom', () => {
    // a transformer and its load 5 mm apart (same id, as imported), a fuse 15 cm away (at about 28° N)
    const fc = spreadStacked<FeatureCollection>({
      type: 'FeatureCollection',
      features: [
        dev('DT-1', 'spot_load', 77.25844605, 28.7164972),
        dev('DT-1', 'transformer', 77.2584461, 28.7164971),
        dev('FU-1', 'fuse', 77.2584445, 28.7164984),
      ],
    });
    expect(slotOf(fc, 'FU-1', 'fuse')).toBe(0);
    expect(slotOf(fc, 'DT-1', 'transformer')).toBe(1);
    expect(slotOf(fc, 'DT-1', 'spot_load')).toBe(2);
    // one connector from the fuse's (true) position, two symbols long
    const [leader] = leaders(fc);
    expect(leader.properties?.['len']).toBe(2);
    expect((leader.geometry as { coordinates: number[] }).coordinates).toEqual([77.2584445, 28.7164984]);
  });

  it('draws every device of a drop from the top point, so the symbols hang on the connector (true position kept)', () => {
    // the case seen on the map: fuse FU-54109, transformer and load DT-8915 about 0.4 m apart
    const fc = spreadStacked<FeatureCollection>({
      type: 'FeatureCollection',
      features: [
        dev('DT-8915', 'spot_load', 77.2588929, 28.716426),
        dev('DT-8915', 'transformer', 77.2588929, 28.7164259),
        dev('FU-54109', 'fuse', 77.2588949, 28.7164229),
      ],
    });
    const at = (type: string) => fc.features.find((f) => f.properties?.['type'] === type)!;
    for (const type of ['fuse', 'transformer', 'spot_load']) {
      expect((at(type).geometry as { coordinates: number[] }).coordinates).toEqual([77.2588949, 28.7164229]);
    }
    expect(at('spot_load').properties?.['true_lon']).toBe(77.2588929);
    expect(at('spot_load').properties?.['true_lat']).toBe(28.716426);
  });

  it('devices metres apart are not stacked and get no connector', () => {
    const fc = spreadStacked<FeatureCollection>({
      type: 'FeatureCollection',
      features: [dev('A', 'switch', 77.2, 28.7), dev('C', 'breaker', 77.2001, 28.7)],
    });
    expect(slotOf(fc, 'A', 'switch')).toBe(0);
    expect(slotOf(fc, 'C', 'breaker')).toBe(0);
    expect(leaders(fc)).toEqual([]);
  });

  it('leaves lines and nodes untouched', () => {
    const line: Feature = { type: 'Feature', geometry: { type: 'LineString', coordinates: [[0, 0], [1, 1]] }, properties: { layer: 'section' } };
    const node: Feature = { type: 'Feature', geometry: { type: 'Point', coordinates: [0, 0] }, properties: { layer: 'node' } };
    const out = spreadStacked<FeatureCollection>({ type: 'FeatureCollection', features: [line, node] }).features;
    expect(out[0]).toBe(line);
    expect(out[1]).toBe(node);
  });

  it('builds MapLibre expressions from numbers only (map data cannot carry arrays)', () => {
    const icon = stackIconOffset() as unknown[];
    expect(icon[0]).toBe('match');
    expect(icon).toContainEqual(['literal', [0, 2 * STACK_SPACING]]); // second below the first
    const text = JSON.stringify(stackTextOffset());
    expect(text).toContain('"interpolate"');
    expect(text).toContain(`[2.8,${(2 * STACK_SPACING) / 10}]`); // zoom 21: right of the icon, two places down
  });

  it('connector images are a thin vertical line of the drop length', () => {
    const img = leaderImage(MAX_SLOT);
    expect(img.height).toBe(MAX_SLOT * STACK_SPACING);
    expect(img.data.length).toBe(img.width * img.height * 4);
  });
});
