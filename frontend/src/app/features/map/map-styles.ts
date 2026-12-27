import type { ExpressionSpecification, StyleSpecification } from 'maplibre-gl';

export const GLYPHS = 'https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf';
export const FONT = ['Noto Sans Regular'];
/** Colours of the markers of a study, by what they mark. */
export const MARKER_COLORS = ['match', ['get', 'marker'], 'worst', '#c2255c', 'violation_new', '#e03131', 'violation_cleared', '#2f9e44',
  'connection', '#1c7ed6', 'placement', '#7048e8', 'failing_device', '#e8590c', '#495057'] as unknown as ExpressionSpecification;
/** Headline markers (worst point, connection, placements) always have their text; many-of-a-kind markers from zoom 16. */
export const MARKER_TEXT = ['step', ['zoom'],
  ['case', ['in', ['get', 'marker'], ['literal', ['failing_device', 'violation_new', 'violation_cleared']]], '', ['get', 'label']],
  16, ['get', 'label']] as unknown as ExpressionSpecification;
export const SCHEMATIC_SCALE = 0.00002; // must match backend gridplan.services.geojson.SCHEMATIC_SCALE

export interface Basemap {
  id: string;
  label: string;
  style: string | StyleSpecification;
}

const osmRaster: StyleSpecification = {
  version: 8,
  glyphs: GLYPHS,
  sources: {
    osm: {
      type: 'raster',
      tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
      tileSize: 256,
      maxzoom: 19,
      attribution: '&copy; OpenStreetMap contributors',
    },
  },
  layers: [{ id: 'osm', type: 'raster', source: 'osm' }],
};

const satellite: StyleSpecification = {
  version: 8,
  glyphs: GLYPHS,
  sources: {
    esri: {
      type: 'raster',
      tiles: ['https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}'],
      tileSize: 256,
      maxzoom: 19,
      attribution: 'Imagery &copy; Esri, Maxar, Earthstar Geographics',
    },
  },
  layers: [{ id: 'esri', type: 'raster', source: 'esri' }],
};

export const BASEMAPS: Basemap[] = [
  { id: 'osm', label: 'OpenStreetMap raster', style: osmRaster },
  { id: 'positron', label: 'Light (OpenFreeMap)', style: 'https://tiles.openfreemap.org/styles/positron' },
  { id: 'liberty', label: 'Streets (OpenFreeMap)', style: 'https://tiles.openfreemap.org/styles/liberty' },
  { id: 'satellite', label: 'Satellite (Esri World Imagery)', style: satellite },
  // no map underneath: only the network, on a plain background (no tiles are loaded)
  { id: 'none', label: 'None (network only)', style: { version: 8, glyphs: GLYPHS, sources: {}, layers: [{ id: 'background', type: 'background', paint: { 'background-color': '#fbfcfd' } }] } },
];

export const SCHEMATIC_STYLE: StyleSpecification = {
  version: 8,
  glyphs: GLYPHS,
  sources: {},
  layers: [{ id: 'background', type: 'background', paint: { 'background-color': '#fbfcfd' } }],
};

/** Colour of a high-voltage line by its nominal kV: under 100, 100 to 200, above. */
export const HV_COLOR: any = ['step', ['coalesce', ['get', 'kv'], 0], '#9c36b5', 100, '#c2255c', 200, '#364fc7'];

export const PHASE_COLORS: [string, string][] = [
  ['ABC', '#1f2a37'],
  ['A', '#d9480f'],
  ['B', '#d4a106'],
  ['C', '#1c7ed6'],
  ['AB', '#7048e8'],
  ['AC', '#7048e8'],
  ['BC', '#7048e8'],
];
