/**
 * Gaussian splats on the processor's side: reads the tiles of a capture, brings splats into the order in which they are
 * drawn, and finds the place that a ray meets.
 *
 * Runs in a worker (splat.worker.ts): sorting half a million splats takes longer than a frame may.
 */
import { Box, Vec3, outside } from './matrix';

/** Every tile has room for this many splats, so that one can take the place of another on the graphics card. */
export const PER_TILE = 16_384;
/** 32-bit numbers per splat on the graphics card: place (3), colour (3 × 10 bits), spread (6 × 16 bits), opacity. */
export const WORDS = 8;
/** Colours reach beyond black and white, as many half-transparent splats add up to one. */
export const COLOURS = { least: -1, span: 4 };

export interface SplatTile {
  count: number;
  /** Metres from the origin of the capture: x east, y up, z south. */
  at: Float32Array;
  packed: Uint32Array;
  /** Around the middles of all splats. */
  box: Box;
}
/** A tile and the number of its first splat among all that are on the graphics card. */
export interface Placed extends SplatTile {
  first: number;
}

interface Json {
  accessors: { bufferView: number; byteOffset?: number; componentType: number; count: number; type: string; normalized?: boolean }[];
  bufferViews: { byteOffset?: number; byteStride?: number }[];
  meshes: { primitives: { attributes: Record<string, number>; extensions?: Record<string, unknown> }[] }[];
  nodes: { mesh: number; translation?: number[]; scale?: number[] }[];
}

const SPLATS = 'KHR_gaussian_splatting';
const C0 = 0.28209479177387814; // of the first spherical harmonic
const PARTS_OF: Record<string, number> = { SCALAR: 1, VEC3: 3, VEC4: 4 };
const NUMBERS = { 5120: Int8Array, 5121: Uint8Array, 5122: Int16Array, 5123: Uint16Array, 5126: Float32Array } as const;
const MOST: Record<number, number> = { 5120: 127, 5121: 255, 5122: 32767, 5123: 65535 };

/** Reads a glTF file with KHR_gaussian_splatting, as gridwright-3d writes it: one mesh, one node, only the base colour. */
export function readSplats(data: ArrayBuffer): SplatTile {
  const head = new DataView(data);
  if (data.byteLength < 20 || head.getUint32(0, true) !== 0x46546c67) throw new Error('This is not a GLB file');
  const length = head.getUint32(12, true);
  const json = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 20, length))) as Json;
  const start = 20 + length + 8; // where the binary part begins
  const node = json.nodes[0];
  const [primitive] = json.meshes[node.mesh].primitives;
  if (!primitive.extensions?.[SPLATS]) throw new Error('This tile holds no Gaussian splats');

  const values = (name: string): Float32Array => {
    const a = json.accessors[primitive.attributes[name]];
    const view = json.bufferViews[a.bufferView];
    const Numbers = NUMBERS[a.componentType as keyof typeof NUMBERS];
    const width = PARTS_OF[a.type];
    const stride = (view.byteStride ?? 0) / Numbers.BYTES_PER_ELEMENT || width; // glTF aligns both to the numbers
    const from = new Numbers(data, start + (view.byteOffset ?? 0) + (a.byteOffset ?? 0), (a.count - 1) * stride + width);
    const by = a.normalized ? 1 / MOST[a.componentType] : 1;
    const out = new Float32Array(a.count * width);
    for (let i = 0, k = 0, row = 0; i < a.count; i++, row += stride) {
      for (let j = 0; j < width; j++) out[k++] = from[row + j] * by;
    }
    return out;
  };
  const at = values('POSITION');
  const turn = values(`${SPLATS}:ROTATION`);
  const size = values(`${SPLATS}:SCALE`);
  const opacity = values(`${SPLATS}:OPACITY`);
  const colour = values(`${SPLATS}:SH_DEGREE_0_COEF_0`);
  const [scale] = node.scale ?? [1]; // the standard allows only the same one for all axes
  const [tx, ty, tz] = node.translation ?? [0, 0, 0];

  const count = opacity.length;
  if (count > PER_TILE) throw new Error(`A tile has more than ${PER_TILE} splats`);
  const packed = new Uint32Array(count * WORDS);
  const floats = new Float32Array(packed.buffer);
  for (let i = 0; i < count; i++) {
    const p = i * 3;
    const w = i * WORDS;
    floats[w] = at[p] = at[p] * scale + tx;
    floats[w + 1] = at[p + 1] = at[p + 1] * scale + ty;
    floats[w + 2] = at[p + 2] = at[p + 2] * scale + tz;
    packed[w + 3] = tenBits(colour[p]) | (tenBits(colour[p + 1]) << 10) | (tenBits(colour[p + 2]) << 20);
    // the covariance of an ellipsoid with these axes: R S Sᵀ Rᵀ
    const x = turn[i * 4];
    const y = turn[i * 4 + 1];
    const z = turn[i * 4 + 2];
    const r = turn[i * 4 + 3];
    const a = size[p] * scale;
    const b = size[p + 1] * scale;
    const c = size[p + 2] * scale;
    const xa = (1 - 2 * (y * y + z * z)) * a;
    const xb = 2 * (x * y - r * z) * b;
    const xc = 2 * (x * z + r * y) * c;
    const ya = 2 * (x * y + r * z) * a;
    const yb = (1 - 2 * (x * x + z * z)) * b;
    const yc = 2 * (y * z - r * x) * c;
    const za = 2 * (x * z - r * y) * a;
    const zb = 2 * (y * z + r * x) * b;
    const zc = (1 - 2 * (x * x + y * y)) * c;
    packed[w + 4] = half(xa * xa + xb * xb + xc * xc) | (half(xa * ya + xb * yb + xc * yc) << 16);
    packed[w + 5] = half(xa * za + xb * zb + xc * zc) | (half(ya * ya + yb * yb + yc * yc) << 16);
    packed[w + 6] = half(ya * za + yb * zb + yc * zc) | (half(za * za + zb * zb + zc * zc) << 16);
    packed[w + 7] = Math.round(opacity[i] * 65535);
  }
  return { count, at, packed, box: boxAround(at) };
}

function boxAround(at: Float32Array): Box {
  const box: [number, number, number, number, number, number] = [Infinity, Infinity, Infinity, -Infinity, -Infinity, -Infinity];
  for (let k = 0; k < 3; k++) {
    for (let i = k; i < at.length; i += 3) {
      if (at[i] < box[k]) box[k] = at[i];
      if (at[i] > box[k + 3]) box[k + 3] = at[i];
    }
  }
  return box;
}

function tenBits(coefficient: number): number {
  const c = (coefficient * C0 + 0.5 - COLOURS.least) / COLOURS.span;
  return Math.round(Math.min(1, Math.max(0, c)) * 1023);
}

const asFloat = new Float32Array(1);
const asBits = new Uint32Array(asFloat.buffer);

/** The bits of a 16-bit floating-point number. */
export function half(value: number): number {
  asFloat[0] = value;
  const bits = asBits[0];
  const sign = (bits >>> 16) & 0x8000;
  const exponent = ((bits >>> 23) & 0xff) - 112;
  if (exponent >= 31) return sign | 0x7bff; // the largest there is
  if (exponent > 0) return sign | (exponent << 10) | ((bits >>> 13) & 0x3ff);
  return exponent < -10 ? sign : sign | (((bits & 0x7fffff) | 0x800000) >>> (14 - exponent));
}

/** The number whose bits these are. */
export function fromHalf(bits: number): number {
  const exponent = (bits >>> 10) & 31;
  const rest = bits & 0x3ff;
  const size = exponent ? (1 + rest / 1024) * 2 ** (exponent - 15) : rest * 2 ** -24;
  return bits & 0x8000 ? -size : size;
}

// --------------------------------------------------------------------- order
const STEPS = 65_536; // of distance: over 500 m less than a centimetre each
const starts = new Uint32Array(STEPS + 1);
let away = new Float32Array(0);
let numbers = new Uint32Array(0);
let steps = new Uint16Array(0);

/**
 * The numbers of the splats, the farthest from the eye first, without those that lie outside the view (its planes; a
 * point is inside where all of them give a positive value).
 */
export function farthestFirst(tiles: readonly Placed[], [x, y, z]: Vec3, view: readonly number[][] = []): Uint32Array<ArrayBuffer> {
  const most = tiles.reduce((sum, t) => sum + t.count, 0);
  if (away.length < most) [away, numbers, steps] = [new Float32Array(most), new Uint32Array(most), new Uint16Array(most)];
  let near = Infinity;
  let far = 0;
  let total = 0;
  for (const { at, count, first, box } of tiles) {
    const through = view.filter((p) => outside([p.map((v) => -v)], box) === false); // the others have all of it inside
    next: for (let i = 0, k = 0; i < count; i++, k += 3) {
      const px = at[k];
      const py = at[k + 1];
      const pz = at[k + 2];
      for (let j = 0; j < through.length; j++) {
        const p = through[j];
        if (p[0] * px + p[1] * py + p[2] * pz + p[3] < 0) continue next;
      }
      const dx = px - x;
      const dy = py - y;
      const dz = pz - z;
      const d = Math.sqrt(dx * dx + dy * dy + dz * dz);
      if (d < near) near = d;
      if (d > far) far = d;
      numbers[total] = first + i;
      away[total++] = d;
    }
  }
  const scale = (STEPS - 1) / (far - near || 1);
  starts.fill(0);
  for (let i = 0; i < total; i++) {
    const step = ((far - away[i]) * scale) | 0;
    steps[i] = step;
    starts[step + 1]++;
  }
  for (let i = 1; i <= STEPS; i++) starts[i] += starts[i - 1];
  const out = new Uint32Array(total);
  for (let i = 0; i < total; i++) out[starts[steps[i]]++] = numbers[i];
  return out;
}

// --------------------------------------------------------------------- pointing
const LEAST = 0.15; // of the light must be held back, or there is nothing
let halves: Float32Array | null = null; // the numbers that 16 bits can stand for

/**
 * Where a ray meets the surface that the splats show, or null: where half of what is held back of the light is reached.
 * `along` has the length 1.
 */
export function meet(tiles: readonly SplatTile[], from: Vec3, along: Vec3): Vec3 | null {
  const [u, v] = beside(along);
  const number = (halves ??= Float32Array.from({ length: 65_536 }, (_, i) => fromHalf(i)));
  const hits: { away: number; holds: number }[] = [];
  for (const { at, packed, count } of tiles) {
    for (let i = 0; i < count; i++) {
      const x = at[i * 3] - from[0];
      const y = at[i * 3 + 1] - from[1];
      const z = at[i * 3 + 2] - from[2];
      const middle = x * along[0] + y * along[1] + z * along[2];
      if (middle <= 0) continue;
      const w = i * WORDS;
      const xx = number[packed[w + 4] & 0xffff];
      const yy = number[packed[w + 5] >>> 16];
      const zz = number[packed[w + 6] >>> 16];
      if (x * x + y * y + z * z - middle * middle > 9 * (xx + yy + zz)) continue; // over three times its size beside the ray
      const xy = number[packed[w + 4] >>> 16];
      const xz = number[packed[w + 5] & 0xffff];
      const yz = number[packed[w + 6] & 0xffff];
      const spread = (a: Vec3): Vec3 =>
        [xx * a[0] + xy * a[1] + xz * a[2], xy * a[0] + yy * a[1] + yz * a[2], xz * a[0] + yz * a[1] + zz * a[2]];
      const [su, sv] = [spread(u), spread(v)];
      const [uu, uv, vv] = [dot(su, u) + 1e-7, dot(su, v), dot(sv, v) + 1e-7];
      const [du, dv] = [x * u[0] + y * u[1] + z * u[2], x * v[0] + y * v[1] + z * v[2]];
      const d = uu * vv - uv * uv;
      const [pu, pv] = [(vv * du - uv * dv) / d, (uu * dv - uv * du) / d];
      const square = du * pu + dv * pv;
      if (square > 9) continue;
      // a flat splat is met where its plane is, not at the distance of its middle
      hits.push({ away: middle - dot(su, along) * pu - dot(sv, along) * pv, holds: (packed[w + 7] / 65535) * Math.exp(-square / 2) });
    }
  }
  hits.sort((a, b) => a.away - b.away);
  const passes = hits.reduce((left, h) => left * (1 - h.holds), 1);
  if (1 - passes < LEAST) return null;
  let left = 1;
  for (const { away: t, holds } of hits) {
    left *= 1 - holds;
    if (left <= (1 + passes) / 2) return [from[0] + along[0] * t, from[1] + along[1] * t, from[2] + along[2] * t];
  }
  return null;
}

const dot = (a: Vec3, b: Vec3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];

/** Two directions at right angles to one and to each other. */
function beside([x, y, z]: Vec3): [Vec3, Vec3] {
  const flat = Math.hypot(x, z);
  const u: Vec3 = flat > 0.01 ? [z / flat, 0, -x / flat] : [1, 0, 0];
  const v: Vec3 = [y * u[2] - z * u[1], z * u[0] - x * u[2], x * u[1] - y * u[0]];
  const long = Math.hypot(...v);
  return [u, [v[0] / long, v[1] / long, v[2] / long]];
}
