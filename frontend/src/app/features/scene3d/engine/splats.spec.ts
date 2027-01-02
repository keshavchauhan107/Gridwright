import { Vec3, inverse, metresToPlace, multiply, planes, shareInside, transform } from './matrix';
import { PER_TILE, Placed, WORDS, farthestFirst, fromHalf, half, meet, readSplats } from './splat-tiles';
import { Ask, Reply, answer } from './splat-work';

interface Splat { at: Vec3; size?: Vec3; turn?: [number, number, number, number]; opacity?: number; colour?: Vec3 }

const LOW: Vec3 = [-100, -10, -50]; // where the whole numbers begin
const STEP = 0.004; // metres for one of them

/** A tile as gridwright-3d writes it: whole numbers for places and sizes, every column in rows of 4 or 8 bytes. */
function glb(splats: readonly Splat[], extension: object = { KHR_gaussian_splatting: {} }): ArrayBuffer {
  const n = splats.length;
  const rows = [8, 8, 8, 4, 12];
  const starts = rows.map((_, i) => rows.slice(0, i).reduce((sum, r) => sum + r * n, 0));
  const bin = new DataView(new ArrayBuffer(rows.reduce((sum, r) => sum + r * n, 0)));
  splats.forEach(({ at, size = [0.1, 0.1, 0.1], turn = [0, 0, 0, 1], opacity = 1, colour = [0, 0, 0] }, i) => {
    at.forEach((v, k) => bin.setUint16(starts[0] + i * 8 + k * 2, Math.round((v - LOW[k]) / STEP), true));
    turn.forEach((v, k) => bin.setInt16(starts[1] + i * 8 + k * 2, Math.round(v * 32767), true));
    size.forEach((v, k) => bin.setUint16(starts[2] + i * 8 + k * 2, Math.round(v / STEP), true));
    bin.setUint8(starts[3] + i * 4, Math.round(opacity * 255));
    colour.forEach((v, k) => bin.setFloat32(starts[4] + i * 12 + k * 4, v, true));
  });
  const kinds = [[5123, 'VEC3'], [5122, 'VEC4', true], [5123, 'VEC3'], [5121, 'SCALAR', true], [5126, 'VEC3']] as const;
  const names = ['POSITION', ...['ROTATION', 'SCALE', 'OPACITY', 'SH_DEGREE_0_COEF_0'].map((k) => `KHR_gaussian_splatting:${k}`)];
  const json = new TextEncoder().encode(JSON.stringify({
    accessors: kinds.map(([componentType, type, normalized], i) => ({ bufferView: i, componentType, count: n, type, normalized })),
    bufferViews: rows.map((byteStride, i) => ({ byteOffset: starts[i], byteStride })),
    meshes: [{ primitives: [{ attributes: Object.fromEntries(names.map((k, i) => [k, i])), extensions: extension }] }],
    nodes: [{ mesh: 0, translation: LOW, scale: [STEP, STEP, STEP] }],
  }));
  const long = Math.ceil(json.length / 4) * 4;
  const out = new DataView(new ArrayBuffer(28 + long + bin.byteLength));
  [0x46546c67, 2, out.byteLength, long, 0x4e4f534a].forEach((v, i) => out.setUint32(i * 4, v, true));
  const bytes = new Uint8Array(out.buffer);
  bytes.fill(32, 20, 20 + long).set(json, 20);
  out.setUint32(20 + long, bin.byteLength, true);
  out.setUint32(24 + long, 0x004e4942, true);
  bytes.set(new Uint8Array(bin.buffer), 28 + long);
  return out.buffer;
}
const tile = (splats: readonly Splat[], first = 0): Placed => ({ ...readSplats(glb(splats)), first });
const near = (found: ArrayLike<number>, wanted: readonly number[], by = 0.005) =>
  wanted.forEach((v, i) => expect(Math.abs(found[i] - v)).toBeLessThan(by));

describe('16-bit numbers', () => {
  it('come back as they were, but for their last digits', () => {
    for (const v of [0, 1, -1, 0.1, 1e-3, 1e-5, 6e-8, 1234.5, -65504]) {
      expect(Math.abs(fromHalf(half(v)) - v)).toBeLessThanOrEqual(Math.max(Math.abs(v) / 1000, 6e-8));
    }
    expect(fromHalf(half(1e9))).toBe(65504);
    expect(fromHalf(half(1e-12))).toBe(0);
  });
});

describe('tiles of splats', () => {
  it('are read with places, spread, colour and opacity', () => {
    const quarter = Math.SQRT1_2; // a quarter turn about z: x goes to y
    const t = readSplats(glb([
      { at: [1, 2, 3], size: [0.4, 0.2, 0.1], turn: [0, 0, quarter, quarter], opacity: 0.6, colour: [1, 0, -1] },
      { at: [-5, 0, 7] },
    ]));
    expect(t.count).toBe(2);
    near(t.at, [1, 2, 3, -5, 0, 7]);
    near(t.box, [-5, 0, 3, 1, 2, 7]);
    const [, , , colour, first, second, third, opacity] = t.packed;
    const spread = [first & 0xffff, first >>> 16, second & 0xffff, second >>> 16, third & 0xffff, third >>> 16].map(fromHalf);
    near(spread, [0.04, 0, 0, 0.16, 0, 0.01], 0.002); // xx xy xz yy yz zz
    expect(opacity / 65535).toBeCloseTo(0.6, 2);
    const [red, green, blue] = [0, 10, 20].map((k) => ((colour >>> k) & 1023) / 1023 * 4 - 1);
    near([red, green, blue], [0.782, 0.5, 0.218]);
    expect(t.packed.length).toBe(2 * WORDS);
  });

  it('are refused if they are something else', () => {
    expect(() => readSplats(new ArrayBuffer(8))).toThrow('not a GLB');
    expect(() => readSplats(glb([{ at: [0, 0, 0] }], {}))).toThrow('no Gaussian splats');
  });
});

describe('the order of splats', () => {
  it('is the farthest first, over all tiles', () => {
    const tiles = [tile([{ at: [0, 0, 1] }, { at: [0, 0, 9] }]), tile([{ at: [0, 0, 5] }, { at: [0, 0, 30] }], PER_TILE)];
    expect([...farthestFirst(tiles, [0, 0, 0])]).toEqual([PER_TILE + 1, 1, PER_TILE, 0]);
    expect([...farthestFirst(tiles, [0, 0, 40])]).toEqual([0, PER_TILE, 1, PER_TILE + 1]);
    expect([...farthestFirst([], [0, 0, 0])]).toEqual([]);
  });

  it('leaves out what is not in view', () => {
    const tiles = [tile([{ at: [-3, 0, 1] }, { at: [2, 0, 2] }, { at: [4, 0, 3] }])];
    expect([...farthestFirst(tiles, [0, 0, 0], [[1, 0, 0, 0]])]).toEqual([2, 1]); // x > 0
    expect([...farthestFirst(tiles, [0, 0, 0], [[1, 0, 0, 10]])]).toEqual([2, 0, 1]); // all of the tile
  });
});

describe('pointing at splats', () => {
  const wall = (z: number, opacity: number): Splat[] =>
    Array.from({ length: 81 }, (_, i) => ({ at: [(i % 9) * 0.1 - 0.4, Math.floor(i / 9) * 0.1 - 0.4, z], size: [0.08, 0.08, 0.004], opacity }));

  it('finds the surface, not the haze before it nor what is behind it', () => {
    const scene = [tile([{ at: [0, 0, 2], opacity: 0.05 }, ...wall(6, 0.9), ...wall(9, 0.9)])];
    near(meet(scene, [0, 0, 0], [0, 0, 1])!, [0, 0, 6], 0.02);
    // a slanting look meets the plane where it crosses it
    const along: Vec3 = [Math.sin(0.05), 0, Math.cos(0.05)];
    near(meet(scene, [0, 0, 0], along)!, [6 * Math.tan(0.05), 0, 6], 0.03);
  });

  it('finds nothing in the empty air, behind the eye or in thin haze', () => {
    const scene = [tile(wall(6, 0.9))];
    expect(meet(scene, [0, 0, 0], [1, 0, 0])).toBeNull();
    expect(meet(scene, [0, 0, 0], [0, 0, -1])).toBeNull();
    expect(meet([tile([{ at: [0, 0, 2], opacity: 0.05 }])], [0, 0, 0], [0, 0, 1])).toBeNull();
  });
});

describe('the worker', () => {
  const ask = (question: Ask) => {
    let found: Reply | undefined;
    answer(question, (reply) => (found = reply));
    return found as unknown as Record<string, ArrayLike<number> & string>;
  };

  it('keeps tiles by their slot and answers about them', () => {
    expect(ask({ kind: 'read', id: 1, slot: 3, data: glb([{ at: [0, 0, 5] }, { at: [0, 0, 2] }]) })['packed'].length).toBe(2 * WORDS);
    expect(Array.from(ask({ kind: 'sort', id: 2, slots: [3, 7], eye: [0, 0, 0], view: [] })['order'])).toEqual([3 * PER_TILE, 3 * PER_TILE + 1]);
    near(ask({ kind: 'meet', id: 3, slots: [3], from: [0, 0, 0], along: [0, 0, 1] })['place'], [0, 0, 2], 0.01);
    ask({ kind: 'read', id: 4, slot: 3, data: glb([{ at: [0, 0, 8] }]) });
    expect(ask({ kind: 'sort', id: 5, slots: [3], eye: [0, 0, 0], view: [] })['order'].length).toBe(1);
  });

  it('says what is wrong with a file', () => {
    expect(ask({ kind: 'read', id: 9, slot: 0, data: new ArrayBuffer(4) })).toEqual({ id: 9, error: 'This is not a GLB file' });
  });
});

describe('matrices for captures', () => {
  // perspective, then turned and moved
  const view = multiply([1.2, 0, 0, 0, 0, 1.6, 0, 0, 0, 0, -1.01, -1, 0, 0, -0.2, 0], [0.6, 0, -0.8, 0, 0, 1, 0, 0, 0.8, 0, 0.6, 0, 3, -2, -9, 1]);

  it('are undone', () => {
    const p: Vec3 = [1.5, -0.7, 2.2];
    near(transform(inverse(view), transform(view, p)), p, 1e-6);
  });

  it('tell which part of a box is in view', () => {
    const middle = transform(inverse(view), [0, 0, 0.5]);
    const box = (r: number) => [...middle.map((v) => v - r), ...middle.map((v) => v + r)] as never;
    expect(shareInside(planes(view), box(0.001))).toBe(1);
    const part = shareInside(planes(view), box(1e4));
    expect(part).toBeGreaterThan(0);
    expect(part).toBeLessThan(0.6);
    expect(shareInside(planes(view, 3), box(3))).toBeGreaterThanOrEqual(shareInside(planes(view), box(3)));
  });

  it('put metres on the map', () => {
    const [lon, lat, height] = metresToPlace([-50, -20, 100], [1000, 5, -2000]); // z points south
    expect((lon + 50) * 104_647).toBeCloseTo(1000, -1);
    expect((lat + 20) * 110_704).toBeCloseTo(2000, -1);
    expect(height).toBe(105);
  });
});
