/** The few 4×4 matrix operations the 3D layer needs, in double precision. Column-major, as WebGL wants them. */
export type Mat4 = Float64Array;
/** min x, min y, min z, max x, max y, max z */
export type Box = readonly [number, number, number, number, number, number];
export type Vec3 = readonly [number, number, number];

/** a × b: first b, then a. */
export function multiply(a: ArrayLike<number>, b: ArrayLike<number>): Mat4 {
  const out = new Float64Array(16);
  for (let c = 0; c < 4; c++) {
    for (let r = 0; r < 4; r++) {
      let sum = 0;
      for (let k = 0; k < 4; k++) sum += a[k * 4 + r] * b[c * 4 + k];
      out[c * 4 + r] = sum;
    }
  }
  return out;
}

/** What undoes a matrix. */
export function inverse(m: ArrayLike<number>): Mat4 {
  // Gauss-Jordan elimination on the rows of the matrix beside the identity
  const rows = [0, 1, 2, 3].map((r) => [...row(m, r), ...[0, 1, 2, 3].map((k) => (k === r ? 1 : 0))]);
  for (let c = 0; c < 4; c++) {
    const best = [...rows.keys()].slice(c).reduce((a, b) => (Math.abs(rows[b][c]) > Math.abs(rows[a][c]) ? b : a));
    [rows[c], rows[best]] = [rows[best], rows[c]];
    rows[c] = rows[c].map((x) => x / rows[c][c]);
    for (let r = 0; r < 4; r++) if (r !== c) rows[r] = rows[r].map((x, i) => x - rows[r][c] * rows[c][i]);
  }
  return Float64Array.from({ length: 16 }, (_, i) => rows[i % 4][4 + (i >> 2)]);
}

/** A point moved by a matrix, with its perspective. */
export function transform(m: ArrayLike<number>, [x, y, z]: Vec3): Vec3 {
  const [a, b, c, w] = [0, 1, 2, 3].map((r) => m[r] * x + m[4 + r] * y + m[8 + r] * z + m[12 + r]);
  return [a / w, b / w, c / w];
}

const row = (m: ArrayLike<number>, r: number) => [m[r], m[4 + r], m[8 + r], m[12 + r]];

/** The point all rays of a perspective matrix pass through: where x, y and w of the result are zero. */
export function eye(m: ArrayLike<number>): Vec3 {
  const [a, b, c] = [row(m, 0), row(m, 1), row(m, 3)];
  const det3 = (i: number, j: number, k: number) =>
    a[i] * (b[j] * c[k] - b[k] * c[j]) - a[j] * (b[i] * c[k] - b[k] * c[i]) + a[k] * (b[i] * c[j] - b[j] * c[i]);
  const d = det3(0, 1, 2);
  return [-det3(3, 1, 2) / d, -det3(0, 3, 2) / d, -det3(0, 1, 3) / d];
}

/** How much the matrix counts as depth for one unit of length. */
export function depthPerUnit(m: ArrayLike<number>): number {
  return Math.hypot(m[3], m[7], m[11]);
}

/** Pixels that a length covers at a distance of the same length, for a view this many pixels wide. */
export function pixelsAtOne(m: ArrayLike<number>, width: number): number {
  return ((Math.hypot(m[0], m[4], m[8]) / depthPerUnit(m)) * width) / 2;
}

/** The six planes of the view, or of one so many times wider and higher; a point is inside where every plane gives a
 *  positive value. */
export function planes(m: ArrayLike<number>, wider = 1): number[][] {
  const w = row(m, 3);
  return [0, 1, 2].flatMap((r) => {
    const v = row(m, r);
    const by = r < 2 ? wider : 1;
    return [w.map((x, i) => x * by + v[i]), w.map((x, i) => x * by - v[i])];
  });
}

/** True if a box lies completely outside one of the planes. */
export function outside(view: number[][], box: Box): boolean {
  return view.some(
    ([a, b, c, d]) => a * box[a > 0 ? 3 : 0] + b * box[b > 0 ? 4 : 1] + c * box[c > 0 ? 5 : 2] + d < 0,
  );
}

/** Roughly which part of a box lies inside all planes, from 18 points in it; never nothing. */
export function shareInside(view: number[][], box: Box): number {
  let count = 0;
  for (let i = 0; i < 18; i++) {
    const at = [((i % 3) + 0.5) / 3, ((i / 9) | 0) / 2 + 0.25, (((i / 3) | 0) % 3) / 3 + 1 / 6].map((t, k) => box[k] + (box[k + 3] - box[k]) * t);
    if (view.every(([a, b, c, d]) => a * at[0] + b * at[1] + c * at[2] + d > 0)) count++;
  }
  return Math.max(count, 0.5) / 18;
}

export function distance(p: Vec3, box: Box): number {
  const gap = (i: 0 | 1 | 2) => Math.max(box[i] - p[i], 0, p[i] - box[i + 3]);
  return Math.hypot(gap(0), gap(1), gap(2));
}

/** Cuts a small square of the view around a pixel out of it, as the whole view. */
export function zoomTo(m: Mat4, x: number, y: number, size: number, width: number, height: number): Mat4 {
  const out = Float64Array.from(m);
  const cx = (2 * x) / width - 1;
  const cy = 1 - (2 * y) / height;
  for (let c = 0; c < 4; c++) {
    out[c * 4] = (width / size) * (m[c * 4] - cx * m[c * 4 + 3]);
    out[c * 4 + 1] = (height / size) * (m[c * 4 + 1] - cy * m[c * 4 + 3]);
  }
  return out;
}

// ---------------------------------------------------------------------- places on the map
const A = 6378137; // WGS84 semi-major axis
const E2 = 6.69437999014e-3;
const MEAN_RADIUS = 6371008.8; // the sphere MapLibre measures heights with
const RAD = Math.PI / 180;

/** Metres per radian of longitude and of latitude (as gridwright_3d/geo.py). */
export function radii(lat: number): [number, number] {
  const s = Math.sin(lat * RAD);
  const w = 1 - E2 * s * s;
  return [(A / Math.sqrt(w)) * Math.cos(lat * RAD), (A * (1 - E2)) / w ** 1.5];
}

/** MapLibre's Mercator height of one metre, which depends on the latitude at the centre of the map. */
export function mercatorPerMetre(centreLat: number): number {
  return 1 / (2 * Math.PI * MEAN_RADIUS * Math.cos(centreLat * RAD));
}

/** From the frame of a tile (metres: x east, y up, z south) to Mercator coordinates (0…1, y south). */
export function placeOnMap([lon, lat, height]: Vec3, perMetre: number): Mat4 {
  const [kx, ky] = radii(lat);
  const m = new Float64Array(16);
  m[0] = 1 / (kx * 2 * Math.PI);
  m[6] = perMetre;
  m[9] = 1 / (ky * 2 * Math.PI * Math.cos(lat * RAD));
  m[12] = (lon + 180) / 360;
  m[13] = 0.5 - Math.asinh(Math.tan(lat * RAD)) / (2 * Math.PI);
  m[14] = height * perMetre;
  m[15] = 1;
  return m;
}

/** Longitude, latitude and height of a point given in metres from an origin (x east, y up, z south). */
export function metresToPlace([lon, lat, height]: Vec3, [x, y, z]: Vec3): Vec3 {
  const [kx, ky] = radii(lat);
  return [lon + x / kx / RAD, lat - z / ky / RAD, height + y];
}

/** A box in the frame of a tile as a box in Mercator coordinates; its heights stay metres. */
export function boxOnMap(box: Box, origin: Vec3): Box {
  const m = placeOnMap(origin, 1);
  return [
    box[0] * m[0] + m[12], box[2] * m[9] + m[13], box[1] + m[14],
    box[3] * m[0] + m[12], box[5] * m[9] + m[13], box[4] + m[14],
  ];
}

/** Bounding region of 3D Tiles (radians and metres) in the frame of a tile. */
export function regionBox(region: readonly number[], [lon, lat, height]: Vec3): Box {
  const [kx, ky] = radii(lat);
  const [west, south, east, north, low, high] = region;
  return [
    (west - lon * RAD) * kx, low - height, (lat * RAD - north) * ky,
    (east - lon * RAD) * kx, high - height, (lat * RAD - south) * ky,
  ];
}
