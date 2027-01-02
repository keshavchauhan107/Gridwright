import type { FeatureCollection, GeoFeature, StudyOverlay } from '../../core/models';
import { CaptureInfo, Clearance, Terrain } from './scene-api';
import {
  ABOVE, buildingsFilter, changeGround, compareLess, creditsOf, followGround, groundFor, groundLines, sceneStyle,
} from './scene-map';

const collection = (...features: Partial<GeoFeature>[]) => ({ type: 'FeatureCollection', bbox: null, properties: {}, features }) as FeatureCollection;
const line = (layer: string, id: string, feeder: string, more = {}): GeoFeature =>
  ({ type: 'Feature', id, geometry: { type: 'LineString', coordinates: [[0, 0], [1, 1]] }, properties: { layer, id, feeder, ...more } });

describe('the map a scene stands on', () => {
  it('draws the lines of the shown feeders, the grid, buried cables and a route', () => {
    const lines = groundLines({
      feeders: ['RVS-01'],
      overview: collection(line('section', 'S1', 'RVS-01'), line('section', 'S2', 'RVS-02'), line('source', 'X', 'RVS-01')),
      grid: collection(line('hv_line', 'H1', ''), line('substation', 'SS', '')),
      details: [collection(line('section', 'C1', 'RVS-01', { conductor: 'cable' }), line('section', 'S1', 'RVS-01', { conductor: 'overhead_line' })), null],
      route: [[0, 0], [2, 2]],
      study: null,
      clearance: null,
      captured: [],
      points: [],
    });
    expect(lines.features.map((f) => [f.properties['kind'], f.properties['id']])).toEqual([
      ['hv', 'H1'], ['line', 'S1'], ['cable', 'C1'], ['route', undefined],
    ]);
    expect(groundLines({ feeders: [], overview: null, grid: null, details: [null], route: null, study: null, clearance: null, captured: [], points: [] }).features).toEqual([]);
  });

  it('colours lines, cables and nodes of the studied feeder as the map does, and marks open switches', () => {
    const point = (layer: string, id: string, feeder: string, more = {}) => ({ ...line(layer, id, feeder, more), geometry: { type: 'Point', coordinates: [0, 0] } }) as GeoFeature;
    const section = (id: string, feeder: string, conductor: string) => ({ ...line('section', id, feeder, { conductor }), id: `section:${id}` });
    const study: StudyOverlay = {
      study_id: 's', name: 'voltage', feeder: 'RVS-01', legend: { kind: 'diverging', unit: 'pu', stops: [[0.9, '#ff0000'], [1, '#00ff00']] },
      values: [{ id: 'section:S1', value: 0.9 }, { id: 'section:C1', value: 1 }, { id: 'node:N1', value: 1 }],
      markers: { type: 'FeatureCollection', features: [
        { type: 'Feature', geometry: { type: 'Point', coordinates: [0, 0] }, properties: { kind: 'worst', label: 'lowest 0.900 pu' } }] },
    };
    const details = [
      collection(section('S1', 'RVS-01', 'overhead_line'), section('C1', 'RVS-01', 'cable'), section('S3', 'RVS-01', 'overhead_line'),
        { ...point('node', 'N1', 'RVS-01'), id: 'node:N1' }, { ...point('node', 'N2', 'RVS-01'), id: 'node:N2' },
        point('device', 'SW1', 'RVS-01', { state: 'open' }), point('device', 'SW2', 'RVS-01', { state: 'closed' })),
      collection(section('S1', 'RVS-02', 'cable')), // the same id in another feeder
    ];
    const { features } = groundLines({ feeders: [], overview: null, grid: null, details, route: null, study, clearance: null, captured: [], points: [] });
    expect(features.map((f) => [f.properties['kind'], f.properties['id'] ?? f.properties['label'], f.properties['colour']])).toEqual([
      ['cable', 'C1', '#00ff00'], ['study', 'S1', '#ff0000'], ['study', 'C1', '#00ff00'], ['value', 'N1', '#00ff00'], ['open', 'SW1', undefined],
      ['cable', 'S1', undefined], ['marker', 'lowest 0.900 pu', undefined],
    ]);
  });

  it('measures from the ground to a conductor that hangs too low, and on to where it should be', () => {
    const at = (more: Partial<Clearance>) => groundLines({ feeders: [], overview: null, grid: null, details: [], route: null, study: null,
      clearance: { lonlat: [-50, -60], text: '4.2 m above the ground, 6 m needed', distance_m: 4.2, required_m: 6, span_m: 35, ...more } as Clearance,
      captured: [], points: [] }).features;
    const [marker, now, missing] = at({});
    expect(marker.properties).toMatchObject({ kind: 'marker', label: '4.2 m above the ground, 6 m needed' });
    expect([now, missing].map((f) => [f.properties['kind'], f.properties['base'], f.properties['top']])).toEqual([['measure', 0, 4.2], ['measure', 4.2, 6]]);
    const wide = (f: (typeof now)) => {
      const [[a, b, c]] = f.geometry.coordinates as unknown as number[][][];
      return [(b[0] - a[0]) * 111_320 * 0.5, (c[1] - b[1]) * 110_574]; // cos 60° = 0.5
    };
    expect(wide(now)).toEqual([expect.closeTo(0.4, 5), expect.closeTo(0.4, 5)]);
    expect(wide(at({ span_m: 400 })[1])).toEqual([expect.closeTo(2, 5), expect.closeTo(2, 5)]); // one looks at it from farther away
    expect(at({ distance_m: -0.5 }).slice(1).map((f) => [f.properties['base'], f.properties['top']])).toEqual([[0, 0], [0, 6]]);
    expect(at({ building_height_m: 5 })).toHaveLength(1);
  });

  it('has one source for the network, and all layers on the ground in one run', () => {
    const terrain = { tiles: ['http://x/{z}/{x}/{y}.png'], tileSize: 512, maxzoom: 12, bounds: [0, 0, 1, 1] as [number, number, number, number], attribution: 'DEM' };
    const { layers, sources, terrain: relief } = sceneStyle('satellite', terrain);
    const onGround = layers.map((l) => ['background', 'raster', 'hillshade', 'line'].includes(l.type));
    expect(onGround).toEqual([...onGround].sort((a, b) => +b - +a));
    expect(onGround.lastIndexOf(true)).toBeLessThan(layers.findIndex((l) => l.id === ABOVE));
    expect(Object.values(sources).filter((s) => s.type === 'geojson')).toHaveLength(1);
    expect(relief?.source).toBe('ground');
    // buildings hide the scene behind them only if they are drawn before it
    for (const solid of ['buildings', 'measure']) expect(layers.findIndex((l) => l.id === solid)).toBeLessThan(layers.findIndex((l) => l.id === ABOVE));
    const visible = layers.filter((l) => l.type === 'raster' && l.layout?.visibility !== 'none').map((l) => l.id);
    expect(visible).toEqual(['satellite']);
  });

  it('is flat without an elevation model', () => {
    const { layers, terrain } = sceneStyle('map', null);
    expect(terrain).toBeUndefined();
    expect(layers.some((l) => l.type === 'hillshade')).toBe(false);
  });

  it('takes the camera over the ground on the way, and leaves it free to follow the ground afterwards', () => {
    let landed = () => {};
    const [heights, map] = [[] as number[], {
      transform: { elevation: 100 },
      _elevationFreeze: true,
      _requestedCameraState: { setElevation: (metres: number) => heights.push(metres) },
      _updateElevation(part: number) { this.transform.elevation = 100 + 60 * part; },
      on: (_: string, listener: () => void) => (landed = listener),
    }];
    followGround(map as never);
    map._updateElevation(0.5);
    map._updateElevation(1);
    landed();
    expect([heights, map._elevationFreeze]).toEqual([[130, 160], false]);
  });

  it('lets MapLibre compare a tile only with ground tiles that touch it', () => {
    const asked: string[][] = [];
    const ground = (key: string, z: number, x: number, y: number) => [key, { tileID: { canonical: { z, x, y } } }] as const;
    const tiles = {
      _tiles: Object.fromEntries([ground('same', 14, 5, 9), ground('beside', 14, 6, 9), ground('parent', 12, 1, 2),
        ground('other parent', 12, 2, 2), ground('child', 16, 21, 38), ground('other child', 16, 24, 38)]),
      _renderableTilesKeys: ['same', 'beside', 'parent', 'other parent', 'child', 'other child'],
      _getTerrainCoordsForRegularTile(_: unknown) {
        asked.push([...this._renderableTilesKeys]);
        return 'coords';
      },
    };
    const all = tiles._renderableTilesKeys;
    compareLess({ terrain: { tileManager: tiles } } as never);
    expect(tiles._getTerrainCoordsForRegularTile({ canonical: { z: 14, x: 5, y: 9 } })).toBe('coords');
    expect(asked).toEqual([['same', 'parent', 'child']]);
    expect(tiles._renderableTilesKeys).toBe(all);
    // another version of MapLibre
    for (const other of [null, {}, { tileManager: {} }, { tileManager: { _getTerrainCoordsForRegularTile: 1 } }]) compareLess({ terrain: other } as never);
  });

  it('outlines photographed places, numbers the points of one that is being placed, and leaves its buildings out', () => {
    const ring: [number, number][] = [[0, 0], [1, 0], [1, 1], [0, 0]];
    const { features } = groundLines({ feeders: [], overview: null, grid: null, details: [], route: null, study: null, clearance: null,
      captured: [ring], points: [{ at: [0.5, 0.5], label: '1' }] });
    expect(features.map((f) => [f.properties['kind'], f.geometry.type, f.properties['label']])).toEqual([
      ['capture', 'LineString', undefined], ['marker', 'Point', '1'],
    ]);
    expect(JSON.stringify(buildingsFilter([ring]))).toContain('MultiPolygon');
    expect(buildingsFilter([])).toEqual(['!=', ['get', 'hide_3d'], true]);
  });

  it('names who made the captures, whatever stands in their credit', () => {
    const by = (credit: string) => ({ credit }) as CaptureInfo;
    expect(creditsOf([by('Somebody. https://example.org/a'), by('Somebody. https://example.org/a'), by('<img src=x>'), by('')]))
      .toBe('<a href="https://example.org/a" target="_blank" rel="noopener">Somebody.</a> | &lt;img src=x&gt;');
  });

  it('puts another ground under an open map', () => {
    const told: unknown[] = [];
    const there = new Set(['relief', 'ground']);
    const map = {
      setTerrain: (t: unknown) => told.push(t), getLayer: (id: string) => there.has(id), getSource: (id: string) => there.has(id),
      removeLayer: (id: string) => told.push(`- layer ${id}`), removeSource: (id: string) => told.push(`- ${id}`),
      addSource: (id: string, s: { tiles: string[] }) => told.push(`+ ${id} ${s.tiles[0]}`),
      addLayer: (l: { id: string }, before: string) => told.push(`+ layer ${l.id} below ${before}`), setSourceTileLodParams: () => told.push('coarser'),
    };
    changeGround(map as never, { tiles: ['new'], tileSize: 256, maxzoom: 15, bounds: [0, 0, 1, 1], attribution: '' } as unknown as Terrain, 'map');
    expect(told).toEqual([null, '- layer relief', '- ground', '- relief', '+ ground new', '+ relief new', '+ layer relief below capture',
      { source: 'ground', exaggeration: 1 }, 'coarser']);
    told.length = 0;
    there.clear();
    changeGround(map as never, null, 'map');
    expect(told).toEqual([null]);
  });

  it('starts on the ground that is most like the map of the 2D view', () => {
    expect(['satellite', 'none', 'osm', 'positron'].map(groundFor)).toEqual(['satellite', 'plain', 'map', 'map']);
  });
});
