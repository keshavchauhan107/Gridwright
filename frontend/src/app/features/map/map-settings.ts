/** The map view's settings (Map settings panel), kept in localStorage per browser. */
export interface MapSettings {
  basemap: string;
  /** Opacity of raster basemaps (OpenStreetMap, satellite), 0–1: lower = the network stands out more; 0 hides the map. */
  basemapOpacity: number;
  /** Multiplier on device symbol sizes. */
  symbolScale: number;
  labels: boolean;
  nodes: boolean;
  overview: boolean;
  /** High-voltage lines of the grid that feeds the substations. */
  hvLines: boolean;
  scaleBar: boolean;
  rotate: boolean;
}

export const DEFAULT_MAP_SETTINGS: MapSettings = {
  basemap: 'osm',
  basemapOpacity: 1,
  symbolScale: 1,
  labels: true,
  nodes: true,
  overview: true,
  hvLines: true,
  scaleBar: true,
  rotate: true,
};

export const SYMBOL_SCALES: { value: number; label: string }[] = [
  { value: 0.8, label: 'Small' },
  { value: 1, label: 'Normal' },
  { value: 1.3, label: 'Large' },
];

const KEY = 'gridplan.mapSettings';

export function loadMapSettings(): MapSettings {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw) return { ...DEFAULT_MAP_SETTINGS, ...(JSON.parse(raw) as Partial<MapSettings>) };
  } catch {
    /* storage unavailable or corrupt */
  }
  return { ...DEFAULT_MAP_SETTINGS };
}

export function saveMapSettings(s: MapSettings): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(s));
  } catch {
    /* storage unavailable */
  }
}
