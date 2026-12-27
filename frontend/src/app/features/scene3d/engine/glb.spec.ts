import { names, poles, tile, tileset } from './fixtures/riverside';
import { ElementRef, Tile, WIRE, readTile } from './glb';
import { Vec3, mercatorPerMetre, placeOnMap } from './matrix';

const text = (e: ElementRef) => `${e.kind}/${e.feeder}/${e.id}`;
const fine = names.filter((n) => n.startsWith('t/17'));
const coarse = names.filter((n) => n.startsWith('t/16'));
const all = (found: string[]) => new Set(found.flatMap((n) => readTile(tile(n)).elements().map(text)));

/** The origin of a tile: that of its block in the tileset. */
function originOf(name: string): Vec3 {
  const block = tileset.root.children.find((b) => b.content.uri === name || b.children.some((c) => c.content.uri === name));
  return block!.extras.origin as unknown as Vec3;
}

function moves(t: Tile, index: number): Vec3[] {
  const { moves } = t.instances[index];
  const view = new DataView(t.data);
  return Array.from({ length: moves.count }, (_, i) =>
    [0, 4, 8].map((k) => view.getFloat32(moves.offset + i * moves.stride + k, true)) as unknown as Vec3);
}

describe('readTile', () => {
  it('names the elements as the rest of the app does', () => {
    const found = all(fine);
    for (const e of ['structure//P1', 'device/RVS-01/transformer:T1', 'device/RVS-01/switch:SW1', 'section/RVS-01/S5',
      'section/RVS-02/S1', 'lv_segment/RVS-01/V1']) expect(found).toContain(e);
  });

  it('knows no feeder where nothing in a tile belongs to one', () => {
    const data = tile(fine[0]).slice(0);
    const [column, other] = ['"feeder":{"values"', '"nobody":{"values"'].map((t) => new TextEncoder().encode(t));
    const bytes = new Uint8Array(data);
    const at = bytes.findIndex((_, i) => column.every((c, k) => bytes[i + k] === c));
    expect(at).toBeGreaterThan(0);
    bytes.set(other, at); // as if the property were left out
    const [found, whole] = [readTile(data).elements(), readTile(tile(fine[0])).elements()];
    expect(found).toEqual(whole.map((e) => ({ ...e, feeder: '' })));
  });

  it('shows large devices, poles and lines from far, but not what would be smaller than a pixel', () => {
    const found = all(coarse);
    for (const e of ['device/RVS-01/transformer:T1', 'device/RVS-01/recloser:R1', 'structure//P1', 'section/RVS-01/S5',
      'section/RVS-02/S1']) expect(found).toContain(e);
    expect(found).not.toContain('device/RVS-01/fuse:F1');
    expect(all(fine)).toContain('device/RVS-01/fuse:F1');
  });

  it('puts every pole where the data has it', () => {
    const at = new Map<string, Vec3>();
    for (const name of fine) {
      const t = readTile(tile(name));
      const elements = t.elements();
      const view = new DataView(t.data);
      const origin = originOf(name);
      const m = placeOnMap(origin, mercatorPerMetre(origin[1]));
      t.instances.forEach((group, g) => {
        moves(t, g).forEach(([x, y, z], i) => {
          const element = elements[view.getUint16(group.features.offset + i * group.features.stride, true)];
          if (element.kind !== 'structure') return;
          // the pole itself stands on the ground; crossarms and lamps of the same structure hang higher
          const old = at.get(element.id);
          const lon = (m[0] * x + m[12]) * 360 - 180;
          const lat = (Math.atan(Math.sinh(Math.PI * (1 - 2 * (m[9] * z + m[13])))) * 180) / Math.PI;
          if (!old || y + origin[2] < old[2]) at.set(element.id, [lon, lat, y + origin[2]]);
        });
      });
    }
    expect([...at.keys()].filter((id) => poles[id]).sort()).toEqual(Object.keys(poles).sort());
    for (const [id, [lon, lat, ground]] of Object.entries(poles)) {
      const found = at.get(id)!;
      expect(Math.abs(found[0] - lon)).toBeLessThan(1e-7); // about a centimetre
      expect(Math.abs(found[1] - lat)).toBeLessThan(1e-7);
      expect(Math.abs(found[2] - ground)).toBeLessThan(0.01);
    }
  });

  it('keeps every number inside the tile', () => {
    for (const name of names) {
      const t = readTile(tile(name));
      const count = t.elements().length;
      const view = new DataView(t.data);
      expect(t.wires!.count % 2).toBe(0);
      expect(t.wires!.stride).toBe(WIRE.size);
      for (let i = 0; i < t.wires!.count; i++) {
        const corner = t.wires!.offset + i * WIRE.size;
        expect(view.getUint16(corner + WIRE.feature, true)).toBeLessThan(count);
        const [radius, phase, surface, bits] = [0, 1, 2, 3].map((k) => view.getUint8(corner + WIRE.look + k));
        expect(radius).toBeGreaterThan(0);
        expect(phase).toBeLessThan(5);
        expect(surface).toBeLessThan(6);
        expect(bits).toBeLessThan(8);
      }
      for (const g of t.instances) {
        expect(g.corners.buffer).toBe(1); // shapes are shared by all tiles
        expect([g.moves, g.turns, g.features].every((v) => v.buffer === 0 && v.count === g.moves.count)).toBe(true);
      }
    }
  });

  it('refuses anything that is not a GLB file', () => {
    expect(() => readTile(new TextEncoder().encode('<html>Not found, but long enough</html>').buffer)).toThrow('not a GLB');
    expect(() => readTile(new ArrayBuffer(3))).toThrow('not a GLB');
  });
});
