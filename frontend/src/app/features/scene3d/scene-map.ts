/** The map a scene stands on: base picture, relief, ground, the lines that show the network from far, and labels. */
import type { ExpressionFilterSpecification, Map as MapLibreMap, StyleSpecification } from 'maplibre-gl';

import type { FeatureCollection, GeoFeature, StudyOverlay } from '../../core/models';
import { FONT, GLYPHS, HV_COLOR, MARKER_COLORS, MARKER_TEXT } from '../map/map-styles';
import { creditOf } from './captures';
import { colourAt } from './elements';
import type { ElementRef } from './engine/glb';
import type { CaptureInfo, Clearance, Terrain } from './scene-api';

export type Ground = 'map' | 'satellite' | 'plain';
export const GROUNDS: { id: Ground; label: string }[] = [
  { id: 'map', label: 'Street map' },
  { id: 'satellite', label: 'Satellite' },
  { id: 'plain', label: 'Plain' },
];
/** The ground that comes closest to the base map chosen for the 2D map. */
export const groundFor = (basemap: string): Ground =>
  basemap === 'satellite' ? 'satellite' : basemap === 'none' ? 'plain' : 'map';

/** The layers of the ground, and with which choice they are shown: a photograph has its own light and shade. */
export const ON: Record<'map' | 'satellite' | 'relief', Ground[]> = { map: ['map'], satellite: ['satellite'], relief: ['map', 'plain'] };

export const MAX_PITCH = 80;
/** Beyond this zoom the conductors themselves are visible, and the lines on the ground would only repeat them. */
const LINES_UNTIL = 15.5;
/** The scene is drawn below this layer: what comes from here on is written over it. */
export const ABOVE = 'markers';
const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [], bbox: null, properties: {} };

/** Buildings of OpenStreetMap with their heights, from the provider of the light base maps of the 2D view. */
const BUILDINGS = 'https://tiles.openfreemap.org/planet';

const raster = (tiles: string, attribution: string) => ({ type: 'raster' as const, tiles: [tiles], tileSize: 256, maxzoom: 19, attribution });

/** The elevation model as two sources of the same tiles: a relief that shares the ground's source makes MapLibre redraw
 *  without end when it is hidden. */
function heights({ tiles, tileSize, maxzoom, bounds, attribution }: Terrain) {
  const dem = { type: 'raster-dem' as const, tiles, tileSize, maxzoom, encoding: 'terrarium' as const, bounds };
  return { ground: { ...dem, attribution }, relief: dem };
}
const relief = (ground: Ground) => ({ id: 'relief', type: 'hillshade' as const, source: 'relief',
  layout: shown(ON.relief.includes(ground)), paint: { 'hillshade-exaggeration': 0.3 } });
const STANDS_ON = { source: 'ground', exaggeration: 1 };

/** Coarser ground towards the horizon: otherwise MapLibre paints all of it again in every frame (docs/adr/0019). It
 *  applies to the sources that there are. */
export const coarserFarAway = (map: MapLibreMap): void => void map.setSourceTileLodParams(14, 3);

/** Puts another elevation model under an open map, or none. */
export function changeGround(map: MapLibreMap, terrain: Terrain | null, ground: Ground): void {
  map.setTerrain(null);
  if (map.getLayer('relief')) map.removeLayer('relief');
  for (const id of ['ground', 'relief']) if (map.getSource(id)) map.removeSource(id);
  if (!terrain) return;
  for (const [id, source] of Object.entries(heights(terrain))) map.addSource(id, source);
  map.addLayer(relief(ground), 'capture');
  map.setTerrain(STANDS_ON);
  coarserFarAway(map);
}

/**
 * First everything that lies on the ground, in one run: MapLibre paints each run into its own textures, of which it
 * keeps 30, so a point or label between them would double the work of every frame (docs/adr/0019).
 */
export function sceneStyle(ground: Ground, terrain: Terrain | null): StyleSpecification {
  return {
    version: 8,
    glyphs: GLYPHS,
    light: { anchor: 'map', position: [1.5, 229, 40], intensity: 0.3 }, // from where the scene is lit (engine/shaders.ts)
    sources: {
      map: raster('https://tile.openstreetmap.org/{z}/{x}/{y}.png', '&copy; OpenStreetMap contributors'),
      satellite: raster('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
        'Imagery &copy; Esri, Maxar, Earthstar Geographics'),
      ...(terrain ? heights(terrain) : {}),
      network: { type: 'geojson', data: EMPTY as never },
      buildings: { type: 'vector', url: BUILDINGS, minzoom: 14 }, // coarser tiles, for places far away, have no heights
    },
    layers: [
      { id: 'plain', type: 'background', paint: { 'background-color': '#c3c8ae' } },
      { id: 'map', type: 'raster', source: 'map', layout: shown(ON.map.includes(ground)), paint: { 'raster-saturation': -0.25 } },
      { id: 'satellite', type: 'raster', source: 'satellite', layout: shown(ON.satellite.includes(ground)) },
      ...(terrain ? [relief(ground)] : []),
      // where photographs show the place, for those who look from too far away to see them
      { id: 'capture', type: 'line', source: 'network', filter: isKind('capture'), maxzoom: 16.5,
        paint: { 'line-color': '#7048e8', 'line-width': 2, 'line-dasharray': [3, 2] } },
      // nearby only a trace: the scene shows the line itself, but not beyond the area around its feeders
      { id: 'hv', type: 'line', source: 'network', filter: isKind('hv'),
        paint: { 'line-color': HV_COLOR, 'line-width': 3, 'line-opacity': ['interpolate', ['linear'], ['zoom'], 14.5, 0.7, 16, 0.2] } },
      { id: 'lines', type: 'line', source: 'network', filter: isKind('line'), maxzoom: LINES_UNTIL,
        paint: { 'line-color': '#0f766e', 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 0.8, 15, 2.5] } },
      // a study's values with a dark edge, like its conductors nearby: many legends are pale in the middle
      { id: 'study-edge', type: 'line', source: 'network', filter: isKind('study'), maxzoom: LINES_UNTIL, layout: ROUND,
        paint: { 'line-color': EDGE, 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 4.5, 15, 8] } },
      { id: 'study', type: 'line', source: 'network', filter: isKind('study'), maxzoom: LINES_UNTIL, layout: ROUND,
        paint: { 'line-color': ['get', 'colour'], 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 2.5, 15, 5] } },
      { id: 'cable-selected', type: 'line', source: 'network', filter: cableFilter(null), minzoom: 14,
        paint: { 'line-color': '#4dabf7', 'line-width': 9 } },
      { id: 'cables', type: 'line', source: 'network', filter: isKind('cable'), minzoom: 14,
        paint: { 'line-color': ['coalesce', ['get', 'colour'], '#364fc7'], 'line-dasharray': [2.5, 1.5], 'line-width': 3.5 } },
      { id: 'route', type: 'line', source: 'network', filter: isKind('route'),
        paint: { 'line-color': '#1a8754', 'line-width': 4, 'line-dasharray': [2, 1] } },
      // from here on nothing lies on the ground any more
      { id: 'buildings', type: 'fill-extrusion', source: 'buildings', 'source-layer': 'building', minzoom: 15,
        filter: buildingsFilter([]),
        paint: { 'fill-extrusion-color': '#ddd8cd', 'fill-extrusion-height': ['get', 'render_height'],
          'fill-extrusion-base': ['get', 'render_min_height'] } },
      { id: 'measure', type: 'fill-extrusion', source: 'network', filter: isKind('measure'),
        paint: { 'fill-extrusion-color': ['get', 'colour'], 'fill-extrusion-height': ['get', 'top'], 'fill-extrusion-base': ['get', 'base'] } },
      { id: 'values', type: 'circle', source: 'network', filter: isKind('value'),
        paint: { 'circle-color': ['get', 'colour'], 'circle-radius': ['interpolate', ['linear'], ['zoom'], 11, 2, 16, 4.5, 20, 11],
          'circle-pitch-alignment': 'map', 'circle-stroke-color': EDGE, 'circle-stroke-width': 1.5 } },
      { id: ABOVE, type: 'circle', source: 'network', filter: isKind('marker'),
        paint: { 'circle-radius': 7, 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 2, 'circle-color': MARKER_COLORS } },
      { id: 'marker-texts', type: 'symbol', source: 'network', filter: isKind('marker'),
        layout: { ...LABEL, 'text-field': MARKER_TEXT, 'text-offset': [0, 1] }, paint: { ...HALO, 'text-color': '#1f2a37' } },
      // below the foot of the pole, clear of the conductors
      { id: 'open', type: 'symbol', source: 'network', filter: isKind('open'), minzoom: 16,
        layout: { ...LABEL, 'text-field': 'Open', 'text-offset': [0, 0.4] }, paint: { ...HALO, 'text-color': '#2b8a3e' } },
    ],
    ...(terrain ? { terrain: STANDS_ON } : {}),
    sky: { 'sky-color': '#8fb8e0', 'horizon-color': '#e8eef2', 'fog-color': '#e8eef2', 'sky-horizon-blend': 0.6,
      'horizon-fog-blend': 0.6, 'fog-ground-blend': 0.9 },
  };
}

const EDGE = '#343a40';
const ROUND = { 'line-cap': 'round' as const, 'line-join': 'round' as const };
const LABEL = { 'text-font': FONT, 'text-size': 13, 'text-anchor': 'top' as const, 'text-optional': true };
const HALO = { 'text-halo-color': '#ffffff', 'text-halo-width': 1.8 };

/** What MapLibre 5 has no public switch for. */
interface Inside {
  _elevationFreeze?: boolean;
  _updateElevation?: (part: number) => void;
  _requestedCameraState?: { setElevation(metres: number): void };
  transform?: { elevation: number };
}

/**
 * Repairs two things about flights over uneven ground (docs/adr/0019). On the way, MapLibre works out how high the ground
 * is, but then goes on with the height at the start: uphill the camera ends inside the hill, and is lifted and tilted.
 * And after a flight it keeps that height, so if the elevation of the new place arrives later, the camera stays below it.
 */
export function followGround(map: MapLibreMap): void {
  const inside = map as unknown as Inside;
  const update = inside._updateElevation?.bind(map);
  if (update) {
    inside._updateElevation = (part) => {
      update(part);
      if (inside.transform) inside._requestedCameraState?.setElevation(inside.transform.elevation);
    };
  }
  map.on('moveend', () => (inside._elevationFreeze = false));
}

interface TilePlace { z: number; x: number; y: number }
interface GroundTiles {
  _tiles?: Record<string, { tileID: { canonical: TilePlace } }>;
  _renderableTilesKeys?: string[];
  _getTerrainCoordsForRegularTile?: (tile: { canonical: TilePlace }) => unknown;
}

/** Whether two map tiles are the same, or one lies in the other. */
function overlap(a: TilePlace, b: TilePlace): boolean {
  const [small, large] = a.z > b.z ? [a, b] : [b, a];
  const up = small.z - large.z;
  return small.x >> up === large.x && small.y >> up === large.y;
}

/**
 * Saves up to a quarter of the time per picture (docs/adr/0019). To paint the ground, MapLibre compares every tile of every
 * source with every ground tile, in each picture, and copies the tile before it looks whether the two overlap. With this it
 * is only shown those that do. For each new terrain.
 */
export function compareLess(map: MapLibreMap): void {
  const ground = (map.terrain as unknown as { tileManager?: GroundTiles } | null)?.tileManager;
  const find = ground?._getTerrainCoordsForRegularTile;
  if (typeof find !== 'function' || !ground?._tiles || !ground._renderableTilesKeys) return;
  ground._getTerrainCoordsForRegularTile = (tile) => {
    const [all, tiles] = [ground._renderableTilesKeys!, ground._tiles!];
    ground._renderableTilesKeys = all.filter((key) => overlap(tiles[key].tileID.canonical, tile.canonical));
    try {
      return find.call(ground, tile);
    } finally {
      ground._renderableTilesKeys = all;
    }
  };
}

export const shown = (on: boolean) => ({ visibility: on ? ('visible' as const) : ('none' as const) });

/** What lies on the ground beside the street map. */
export interface OnGround {
  feeders: readonly string[];
  /** The lines of all feeders, simplified; and the high-voltage grid. */
  overview: FeatureCollection | null;
  grid: FeatureCollection | null;
  /** The feeders whose devices are loaded: for buried cables, which do not stand in the scene, and open switches. */
  details: readonly (FeatureCollection | null)[];
  /** A route that the assistant proposes. */
  route: [number, number][] | null;
  /** Values of a study, in the colours of its legend. */
  study: StudyOverlay | null;
  /** A place where a conductor is too close to something. */
  clearance: Clearance | null;
  /** The outlines of the photographed places. */
  captured: readonly [number, number][][];
  /** The points with which one of them is being placed. */
  points: readonly { at: [number, number]; label: string }[];
}

/** All of it as one source, because every source costs MapLibre time in every frame (docs/adr/0019). */
export function groundLines({ feeders, overview, grid, details, route, study, clearance, captured, points }: OnGround): FeatureCollection {
  const shownFeeders = new Set(feeders);
  const stops = study?.legend.stops ?? [];
  const values = new Map(stops.length ? study!.values.map((v) => [v.id, Number(v.value)]) : []);
  /** The colour of a feature in the study, by the same ids as on the map. */
  const colour = (f: GeoFeature): string | undefined => {
    const value = f.properties['feeder'] === study?.feeder ? values.get(String(f.id)) : undefined;
    return Number.isFinite(value) ? colourAt(value!, stops) : undefined;
  };
  const line = (kind: string, f: GeoFeature): GeoFeature => {
    const { type, id, geometry, properties: p } = f;
    return { type, id, geometry, properties: { kind, id: p['id'], feeder: p['feeder'], colour: colour(f) } };
  };
  const of = (map: FeatureCollection | null, layer: string) => (map?.features ?? []).filter((f) => f.properties['layer'] === layer);
  return {
    ...EMPTY,
    features: [
      ...of(grid, 'hv_line').map((f) => line('hv', f)),
      ...of(overview, 'section').filter((f) => shownFeeders.has(String(f.properties['feeder']))).map((f) => line('line', f)),
      ...details.flatMap((d) => [
        ...of(d, 'section').filter((f) => f.properties['conductor'] === 'cable').map((f) => line('cable', f)),
        ...of(d, 'section').filter(colour).map((f) => line('study', f)),
        ...of(d, 'node').filter(colour).map((f) => line('value', f)),
        ...of(d, 'device').filter((f) => f.properties['state'] === 'open').map((f) => line('open', f)),
      ]),
      ...(study?.markers?.features ?? []).map(({ geometry, properties: { kind: marker, label } }, i): GeoFeature =>
        ({ type: 'Feature', id: `marker:${i}`, geometry, properties: { kind: 'marker', marker, label } })),
      ...captured.map((ring, i): GeoFeature =>
        ({ type: 'Feature', id: `capture:${i}`, geometry: { type: 'LineString', coordinates: ring }, properties: { kind: 'capture' } })),
      ...points.map(({ at, label }, i): GeoFeature =>
        ({ type: 'Feature', id: `point:${i}`, geometry: { type: 'Point', coordinates: at }, properties: { kind: 'marker', marker: 'placement', label } })),
      ...(clearance ? measured(clearance) : []),
      ...(route ? [line('route', { type: 'Feature', id: 'route', geometry: { type: 'LineString', coordinates: route }, properties: {} })] : []),
    ],
  };
}

/** Half the width of the measure at a finding, in metres: at least, and as a part of the span, which fills the view. */
const HALF = 0.2;
const HALF_OF_SPAN = 1 / 400;

/** A finding at its place: what it says and, over the ground, a measure up to the conductor and on to where it should be. */
function measured(f: Clearance): GeoFeature[] {
  const [lon, lat] = f.lonlat;
  const half = Math.max(HALF, f.span_m * HALF_OF_SPAN);
  const [dy, dx] = [half / 110_574, half / (111_320 * Math.cos((lat * Math.PI) / 180))];
  const square = [[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]].map(([x, y]) => [lon + x * dx, lat + y * dy]);
  const part = (id: string, base: number, top: number, colour: string) =>
    ({ type: 'Feature', id, geometry: { type: 'Polygon', coordinates: [square] }, properties: { kind: 'measure', base, top, colour } }) as unknown as GeoFeature;
  const now = Math.max(0, f.distance_m);
  return [
    { type: 'Feature', id: 'clearance', geometry: { type: 'Point', coordinates: f.lonlat },
      properties: { kind: 'marker', marker: 'violation_new', label: f.text } },
    ...(f.building_height_m === undefined ? [part('measure:now', 0, now, '#1c7ed6'), part('measure:missing', now, f.required_m, '#e03131')] : []),
  ];
}

const isKind = (kind: string): ExpressionFilterSpecification => ['==', ['get', 'kind'], kind];

const ESCAPED: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };
const escaped = (text: string) => text.replace(/[&<>"]/g, (c) => ESCAPED[c]);

/** Who made the captures that are shown, for the corner of the map with the sources. */
export const creditsOf = (captures: readonly CaptureInfo[]): string =>
  [...new Set(captures.flatMap((c) => creditOf(c) ?? []).map(({ text, url }) =>
    (url ? `<a href="${escaped(url)}" target="_blank" rel="noopener">${escaped(text)}</a>` : escaped(text))))].join(' | ');

/** The buildings of the map, but none where photographs show the real ones. */
export function buildingsFilter(captured: readonly [number, number][][]): ExpressionFilterSpecification {
  const all: ExpressionFilterSpecification = ['!=', ['get', 'hide_3d'], true];
  const photographed = { type: 'MultiPolygon' as const, coordinates: captured.map((ring) => [ring]) };
  return captured.length ? ['all', all, ['>', ['distance', photographed], 0]] : all;
}

export const cableFilter = (e: ElementRef | null): ExpressionFilterSpecification =>
  ['all', isKind('cable'), ['==', ['get', 'id'], e?.id ?? ''], ['==', ['get', 'feeder'], e?.feeder ?? '']];
