/**
 * Reads the tiles of gridwright-3d (GLB, see gridwright-3d/docs/tiles.md). Not a general glTF reader: it knows the
 * three things a tile holds — instances of shared parts, simple shapes in one mesh, line segments (conductors and
 * distant poles) — and hands over where they lie in the file, so the bytes go to the graphics card as they are.
 */

/** An element of the network, as in the rest of the app. */
export interface ElementRef {
  kind: string; // section | device | lv_segment | hv_segment | structure | support
  id: string;
  feeder: string;
}

/** Where a series of values lies: `buffer` 0 is the tile, 1 the shared file of parts. */
export interface Values {
  buffer: number;
  offset: number;
  stride: number;
  count: number;
}
export interface Shape {
  corners: Values; // position (3 floats), normal (3 signed bytes), colour (4 bytes); see CORNER
  indices: Values;
  wide: boolean; // 32-bit indices
}
export interface Instances extends Shape {
  moves: Values;
  turns: Values;
  features: Values;
}
export interface Tile {
  data: ArrayBuffer;
  instances: Instances[];
  solid: Shape | null;
  /** Pairs of corners, one pair per segment. */
  wires: Values | null;
  elements: () => ElementRef[];
}

/** Offsets in bytes inside one corner of a shape and of a wire. */
export const CORNER = { normal: 12, colour: 16, feature: 20 };
export const WIRE = { feature: 12, look: 16, size: 20 };

const KINDS = ['section', 'device', 'lv_segment', 'structure', 'support', 'hv_segment', 'power_transformer', 'substation_equipment'];
const SIZES: Record<number, number> = { 5120: 1, 5121: 1, 5122: 2, 5123: 2, 5125: 4, 5126: 4 };
const PARTS_OF: Record<string, number> = { SCALAR: 1, VEC2: 2, VEC3: 3, VEC4: 4 };
const TRIANGLES = 4;

interface Json {
  accessors?: { bufferView: number; byteOffset?: number; componentType: number; count: number; type: string }[];
  bufferViews?: { buffer: number; byteOffset?: number; byteLength: number; byteStride?: number }[];
  meshes?: { primitives: { attributes: Record<string, number>; indices?: number; mode?: number }[] }[];
  nodes?: {
    mesh: number;
    extensions?: { EXT_mesh_gpu_instancing?: { attributes: Record<string, number> } };
  }[];
  extensions?: { EXT_structural_metadata?: { propertyTables: { count: number; properties: Record<string, Column> }[] } };
}
interface Column {
  values: number;
  stringOffsets?: number;
}

export function readTile(data: ArrayBuffer): Tile {
  const head = new DataView(data);
  if (data.byteLength < 20 || head.getUint32(0, true) !== 0x46546c67) throw new Error('This is not a GLB file');
  const length = head.getUint32(12, true);
  const json = JSON.parse(new TextDecoder().decode(new Uint8Array(data, 20, length))) as Json;
  const start = 20 + length + 8; // where the binary part begins

  const place = (index: number): { buffer: number; offset: number; length: number; stride?: number } => {
    const v = json.bufferViews![index];
    return {
      buffer: v.buffer,
      offset: (v.byteOffset ?? 0) + (v.buffer === 0 ? start : 0),
      length: v.byteLength,
      stride: v.byteStride,
    };
  };
  const values = (index: number): Values => {
    const a = json.accessors![index];
    const v = place(a.bufferView);
    const stride = v.stride ?? SIZES[a.componentType] * PARTS_OF[a.type];
    return { buffer: v.buffer, offset: v.offset + (a.byteOffset ?? 0), stride, count: a.count };
  };

  const tile: Tile = { data, instances: [], solid: null, wires: null, elements: () => [] };
  for (const node of json.nodes ?? []) {
    const [primitive] = json.meshes![node.mesh].primitives;
    const corners = values(primitive.attributes['POSITION']);
    if ((primitive.mode ?? TRIANGLES) !== TRIANGLES) {
      tile.wires = corners;
      continue;
    }
    const indices = values(primitive.indices!);
    const shape: Shape = { corners, indices, wide: json.accessors![primitive.indices!].componentType === 5125 };
    const copies = node.extensions?.EXT_mesh_gpu_instancing?.attributes;
    if (copies) {
      tile.instances.push({
        ...shape,
        moves: values(copies['TRANSLATION']),
        turns: values(copies['ROTATION']),
        features: values(copies['_FEATURE_ID_0']),
      });
    } else {
      tile.solid = shape;
    }
  }

  let found: ElementRef[] | null = null;
  const table = json.extensions?.EXT_structural_metadata?.propertyTables[0];
  if (table) {
    const strings = ({ values: text, stringOffsets }: Column): string[] => {
      const ends = new Uint32Array(data, place(stringOffsets!).offset, table.count + 1);
      const bytes = place(text);
      const decoder = new TextDecoder();
      return Array.from({ length: table.count }, (_, i) =>
        decoder.decode(new Uint8Array(data, bytes.offset + ends[i], ends[i + 1] - ends[i])),
      );
    };
    tile.elements = () => {
      if (!found) {
        const kinds = new Uint8Array(data, place(table.properties['kind'].values).offset, table.count);
        const { id: named, feeder } = table.properties; // no feeder where nothing in the tile belongs to one
        const feeders = feeder ? strings(feeder) : [];
        found = strings(named).map((id, i) => ({ kind: KINDS[kinds[i]], id, feeder: feeders[i] ?? '' }));
      }
      return found;
    };
  }
  return tile;
}
