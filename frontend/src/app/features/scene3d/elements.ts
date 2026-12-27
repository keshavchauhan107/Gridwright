/** How elements of the scene and of the rest of the app correspond, and what is said about them. */
import type { FeatureCollection, GeoFeature, StudyOverlay } from '../../core/models';
import type { ElementRef } from './engine/glb';
import { Rgb, keyOf } from './engine/scene-layer';

type Selected = { type: string; id: string };
const CONDUCTORS = ['overhead_line', 'cable'];

const isConductor = (uid: string) => CONDUCTORS.includes(uid.slice(0, uid.indexOf(':')));
const split = (uid: string): Selected => {
  const cut = uid.indexOf(':');
  return { type: uid.slice(0, cut), id: uid.slice(cut + 1) };
};
const sectionWith = (map: FeatureCollection | null, test: (f: GeoFeature) => boolean) =>
  map?.features.find((f) => f.properties['layer'] === 'section' && test(f));

/** The device whose properties the app shows for an element: a section's are those of its conductor. */
export function deviceOf(e: ElementRef, map: FeatureCollection | null): Selected | null {
  if (e.kind === 'device') return split(e.id);
  if (e.kind !== 'section') return null; // poles and low-voltage lines have no properties panel
  const devices = (sectionWith(map, (f) => f.properties['id'] === e.id)?.properties['devices'] ?? []) as string[];
  const uid = devices.find(isConductor) ?? devices[0];
  return uid ? split(uid) : null;
}

/** The element of the scene for a device selected elsewhere in the app. */
export function elementOf(device: Selected, feeder: string, map: FeatureCollection | null): ElementRef {
  const uid = `${device.type}:${device.id}`;
  if (!CONDUCTORS.includes(device.type)) return { kind: 'device', id: uid, feeder };
  const section = sectionWith(map, (f) => ((f.properties['devices'] ?? []) as string[]).includes(uid));
  return { kind: 'section', id: String(section?.properties['id'] ?? device.id), feeder };
}

/** The name of an element in findings and in what the agents say. */
export const refOf = (e: ElementRef): string => (e.kind === 'section' ? `section:${e.id}` : e.id);

/** The features named by refs (`<type>:<id>`, `section:<id>`, `node:<id>`), as findings and the agents name them. */
export function featuresOf(refs: readonly string[], map: FeatureCollection | null): GeoFeature[] {
  const wanted = new Set(refs);
  return (map?.features ?? []).filter((f) => {
    const p = f.properties;
    return wanted.has(String(f.id)) || wanted.has(`${p['layer']}:${p['id']}`);
  });
}

export function boundsOf(features: readonly GeoFeature[]): [number, number, number, number] | null {
  const points = features.flatMap((f) =>
    f.geometry.type === 'Point' ? [f.geometry.coordinates as number[]] : (f.geometry.coordinates as number[][]));
  if (!points.length) return null;
  const [xs, ys] = [points.map((p) => p[0]), points.map((p) => p[1])];
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

/** The place on the lines of some feeders that is nearest to a point, so that a view opens where there is something. */
export function nearestOn(map: FeatureCollection | null, feeders: ReadonlySet<string>, [lon, lat]: [number, number]): [number, number] | null {
  const narrow = Math.cos((lat * Math.PI) / 180) ** 2;
  let best: { away: number; at: [number, number] } | null = null;
  for (const f of map?.features ?? []) {
    if (!feeders.has(String(f.properties['feeder']))) continue;
    const points = (f.geometry.type === 'Point' ? [f.geometry.coordinates] : f.geometry.coordinates) as number[][];
    for (const [x, y] of points) {
      const away = (x - lon) ** 2 * narrow + (y - lat) ** 2;
      if (!best || away < best.away) best = { away, at: [x, y] };
    }
  }
  return best?.at ?? null;
}

const KINDS: Record<string, string> = {
  section: 'Medium-voltage line', lv_segment: 'Low-voltage line', hv_segment: 'High-voltage line', structure: 'Pole',
};
const words = (name: string) => name[0].toUpperCase() + name.slice(1).replace(/_/g, ' ');

/** What an element is, and its id, or its name if it has one. */
export function titleOf(e: ElementRef, facts: Record<string, unknown> = {}): { kind: string; id: string } {
  const shape = facts['shape'];
  if (e.kind === 'support') return { kind: `${shape === 'portal' ? 'Portal' : 'Pole'} (not in the data)`, id: '' };
  if (e.kind === 'structure' && shape === 'lattice') return { kind: 'Tower', id: e.id };
  if (e.kind === 'device') {
    const { type, id } = split(e.id);
    return { kind: words(type), id };
  }
  return { kind: KINDS[e.kind] ?? words(String(facts['what'] ?? e.kind)), id: String(facts['name'] ?? e.id) };
}

const FACTS: [name: string, label: string, unit: string][] = [
  ['line', 'Line', ''],
  ['nominal_kv', 'Voltage', 'kV'],
  ['voltages_kv', 'Voltages', 'kV'],
  ['ratings_mva', 'Rating', 'MVA'],
  ['state', 'State', ''],
  ['rated_current_a', 'Rated current', 'A'],
  ['shape', 'Shape', ''],
  ['height_above_ground_m', 'Height above ground', 'm'],
  ['length_m', 'Length of the pole', 'm'],
  ['in_ground_m', 'Of it in the ground', 'm'],
  ['ground_elevation_m', 'Ground elevation', 'm'],
  ['span_m', 'Span', 'm'],
  ['spans', 'Spans', ''],
  ['sag_m', 'Sag', 'm'],
  ['lowest_conductor_m', 'Lowest point above ground', 'm'],
  ['conductor_diameter_mm', 'Conductor diameter', 'mm'],
  ['arrangement', 'Arrangement', ''],
  ['size_m', 'Height × length × width', 'm'],
];
const NAMES: Record<string, string> = {
  compact: 'Covered, on spacers', bundle: 'Insulated bundle', rack: 'Bare, one above the other', vertical: 'Bare, one above the other',
  triangular: 'Bare, in a triangle', horizontal: 'Bare, side by side on a crossarm', circular: 'Round', double_t: 'Double-T',
  rectangular: 'Rectangular', lattice: 'Steel lattice', portal: 'Concrete portal', open: 'Open', closed: 'Closed',
};
const NAMED = ['arrangement', 'shape', 'state'];

/** What the scene knows about an element, as rows to show. */
export function rowsOf(facts: Record<string, unknown>): { label: string; value: string }[] {
  return FACTS.flatMap(([name, label, unit]) => {
    const v = facts[name];
    if (v === null || v === undefined) return [];
    const text = Array.isArray(v) ? v.join(' × ') : NAMED.includes(name) ? (NAMES[String(v)] ?? String(v)) : String(v);
    return [{ label: name === 'span_m' && facts['spans'] ? 'Longest span' : label, value: unit ? `${text} ${unit}` : text }];
  });
}

// ---------------------------------------------------------------------- colours
/** `#rrggbb` as the linear light the scene is drawn with. */
export function linear(hex: string): Rgb {
  const n = parseInt(hex.slice(1), 16);
  const [r, g, b] = [n >> 16, (n >> 8) & 255, n & 255].map((v) => {
    const c = v / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return [r, g, b];
}

/** The colour of a value on a legend, mixed between its stops as the map does. */
export function colourAt(value: number, stops: readonly (readonly [number, string])[]): string {
  const next = stops.findIndex(([at]) => value <= at);
  if (next <= 0) return stops[next === 0 ? 0 : stops.length - 1][1];
  const [[low, from], [high, to]] = [stops[next - 1], stops[next]];
  const t = (value - low) / (high - low || 1);
  const part = (hex: string, k: number) => parseInt(hex.slice(1 + 2 * k, 3 + 2 * k), 16);
  const mixed = [0, 1, 2].map((k) => Math.round(part(from, k) + (part(to, k) - part(from, k)) * t).toString(16).padStart(2, '0'));
  return `#${mixed.join('')}`;
}

/** Colours of a study's sections and devices, by `keyOf`. */
export function studyColours(overlay: StudyOverlay | null): Map<string, Rgb> {
  const found = new Map<string, Rgb>();
  const stops = overlay?.legend.stops ?? [];
  if (!overlay || !stops.length) return found;
  for (const { id, value } of overlay.values) {
    if (id.startsWith('node:') || !Number.isFinite(Number(value))) continue; // nodes are no element of the scene
    const section = id.startsWith('section:') || isConductor(id);
    const e = section ? { kind: 'section', id: id.slice(id.indexOf(':') + 1) } : { kind: 'device', id };
    found.set(keyOf({ ...e, feeder: overlay.feeder }), linear(colourAt(Number(value), stops)));
  }
  return found;
}
