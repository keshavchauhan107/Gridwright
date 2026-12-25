/**
 * Devices drawn at (nearly) the same map position — typically a fuse at a tap, the distribution transformer it
 * protects and the load hanging on it — would cover each other on the map. Each such stack is drawn as a short
 * vertical DROP from the point where it connects: the first device (switchgear first, the load last) stays on the
 * line, the others hang below it in SCREEN space (MapLibre `icon-offset`), joined to the line by a thin connector,
 * so they read as connected. Labels sit to the right of each symbol. Positions in the data stay true.
 *
 * Every device of a drop is drawn from the drop's top device's point (the true points of a stack differ by up to
 * STACK_RADIUS_M, tens of pixels at zoom 22+, which would put symbols beside the connector); the true position is
 * kept as `true_lon` / `true_lat`.
 *
 * Each device Point gets a number `slot`: its place in the drop (0 = on the line). A stack also gets one `leader`
 * Point at the connection with `len` = number of symbols below the first; the `leader` layer draws the connector
 * with an image `leader-<len>`. Map data cannot carry arrays (MapLibre's GeoJSON tiling turns them into strings),
 * so the layers turn `slot` into offsets with `match` expressions: `stackIconOffset()` and `stackTextOffset()`.
 */

/** The shape the helper needs: the app's own GeoJSON types and the `geojson` package's both fit. */
interface Feature {
  type?: string;
  geometry: { type: string; coordinates?: unknown } | null;
  properties?: Record<string, unknown> | null;
}

/** Vertical distance between symbols of a drop, in icon units (icons are 48 units tall). */
export const STACK_SPACING = 56;
/** Devices closer than this are drawn as one stack (metres; a symbol covers about 3 m of ground at zoom 21). */
export const STACK_RADIUS_M = 2;
/** `icon-size` of the device layers at zoom 18, 21 and 24 (keep in step with map-view.component.ts). */
export const ICON_SIZE_STOPS: [number, number][] = [[18, 0.7], [21, 1], [24, 1.4]];
/** Longest drop drawn (symbols below the first); bigger stacks pile up at the end (very rare). */
export const MAX_SLOT = 8;
const TEXT_SIZE = 10; // px, the device labels' text-size
const ICON_HALF = 24; // icon units: half an icon's width

/** Top-to-bottom order of a drop: switchgear first (on the line), then what it feeds, the load last. */
const ORDER: Record<string, number> = {
  breaker: 0, recloser: 1, sectionalizer: 2, switch: 3, fuse: 4, regulator: 5, transformer: 6, shunt_capacitor: 7, pv: 8, bess: 8, generator: 8, spot_load: 9,
};

const M_PER_DEG = 111_320;

function point(f: Feature): [number, number] | null {
  if (f.geometry?.type !== 'Point' || f.properties?.['layer'] !== 'device') return null;
  const c = f.geometry.coordinates as [number, number];
  return [c[0], c[1]];
}

/** Group device points lying within STACK_RADIUS_M of a stack's first point (grid hash, so linear time). */
function stacksOf(features: readonly Feature[]): Feature[][] {
  const stacks: { at: [number, number]; items: Feature[] }[] = [];
  const grid = new Map<string, number[]>();
  for (const f of features) {
    const p = point(f);
    if (!p) continue;
    const mx = p[0] * M_PER_DEG * Math.cos((p[1] * Math.PI) / 180);
    const my = p[1] * M_PER_DEG;
    const cx = Math.floor(mx / STACK_RADIUS_M);
    const cy = Math.floor(my / STACK_RADIUS_M);
    let home = -1;
    for (let dx = -1; dx <= 1 && home < 0; dx++) {
      for (let dy = -1; dy <= 1 && home < 0; dy++) {
        for (const i of grid.get(`${cx + dx}:${cy + dy}`) ?? []) {
          const [sx, sy] = stacks[i].at;
          if (Math.hypot(sx - mx, sy - my) <= STACK_RADIUS_M) {
            home = i;
            break;
          }
        }
      }
    }
    if (home >= 0) {
      stacks[home].items.push(f);
      continue;
    }
    stacks.push({ at: [mx, my], items: [f] });
    const key = `${cx}:${cy}`;
    grid.set(key, [...(grid.get(key) ?? []), stacks.length - 1]);
  }
  return stacks.map((s) => s.items);
}

export function spreadStacked<T extends { features: readonly Feature[] }>(fc: T): T {
  const slot = new Map<Feature, number>();
  /** Where a stacked device is drawn: its drop's top device's point (the drop hangs from there). */
  const anchor = new Map<Feature, unknown>();
  const leaders: Feature[] = [];
  for (const list of stacksOf(fc.features)) {
    if (list.length < 2) continue;
    const sorted = [...list].sort(
      (a, b) =>
        (ORDER[String(a.properties?.['type'])] ?? 5) - (ORDER[String(b.properties?.['type'])] ?? 5) ||
        String(a.properties?.['id']).localeCompare(String(b.properties?.['id'])),
    );
    const top = sorted[0];
    sorted.forEach((f, i) => {
      slot.set(f, Math.min(i, MAX_SLOT));
      anchor.set(f, top.geometry!.coordinates);
    });
    leaders.push({
      type: 'Feature',
      geometry: { type: 'Point', coordinates: top.geometry!.coordinates },
      properties: { layer: 'leader', len: Math.min(sorted.length - 1, MAX_SLOT) },
    });
  }
  const features = [
    ...leaders,
    ...fc.features.map((f) => {
      if (point(f) === null) return f;
      const at = anchor.get(f);
      if (at === undefined) return { ...f, properties: { ...f.properties, slot: 0 } };
      // drawn from the drop's top point (a few decimetres apart would put the symbols beside the drop line at high
      // zoom); the true position stays in the properties
      const [lon, lat] = f.geometry!.coordinates as [number, number];
      return {
        ...f,
        geometry: { ...f.geometry!, coordinates: at },
        properties: { ...f.properties, slot: slot.get(f) ?? 0, true_lon: lon, true_lat: lat },
      };
    }),
  ];
  return { ...fc, features } as T;
}

const SLOTS = Array.from({ length: MAX_SLOT }, (_, i) => i + 1);

/** `icon-offset` of a device layer: its place in the drop, downwards (icon units, scaled by icon-size). */
export function stackIconOffset(): unknown {
  return ['match', ['get', 'slot'], ...SLOTS.flatMap((s) => [s, ['literal', [0, s * STACK_SPACING]]]), ['literal', [0, 0]]];
}

/** `text-offset` (with `text-anchor: left`): the label right of its icon, at its place in the drop, at every zoom. */
export function stackTextOffset(): unknown {
  const at = (size: number) => {
    const x = (ICON_HALF * size + 4) / TEXT_SIZE;
    return [
      'match', ['get', 'slot'],
      ...SLOTS.flatMap((s) => [s, ['literal', [x, (s * STACK_SPACING * size) / TEXT_SIZE]]]),
      ['literal', [x, 0]],
    ];
  };
  return ['interpolate', ['linear'], ['zoom'], ...ICON_SIZE_STOPS.flatMap(([z, size]) => [z, at(size)])];
}

/** Connector image for a drop of `len` symbols below the first: a thin vertical line, `len` spacings long. */
export function leaderImage(len: number): { width: number; height: number; data: Uint8ClampedArray } {
  const width = 6;
  const height = Math.max(1, len * STACK_SPACING);
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (const x of [2, 3]) {
      const o = (y * width + x) * 4;
      data[o] = 0x1f;
      data[o + 1] = 0x2a;
      data[o + 2] = 0x37;
      data[o + 3] = 255;
    }
  }
  return { width, height, data };
}
