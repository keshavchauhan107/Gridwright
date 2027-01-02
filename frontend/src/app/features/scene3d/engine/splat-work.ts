/** What is asked of the worker of the splats, and its answers. It keeps the tiles that are on the graphics card. */
import type { Vec3 } from './matrix';
import { PER_TILE, Placed, farthestFirst, meet, readSplats } from './splat-tiles';

/** A slot is the room for one tile on the graphics card; `id` tells answers apart. */
export type Ask =
  | { kind: 'read'; id: number; slot: number; data: ArrayBuffer }
  | { kind: 'sort'; id: number; slots: number[]; eye: Vec3; view: number[][] }
  | { kind: 'meet'; id: number; slots: number[]; from: Vec3; along: Vec3 };
export type Reply =
  | { id: number; packed: Uint32Array<ArrayBuffer> }
  | { id: number; order: Uint32Array<ArrayBuffer> }
  | { id: number; place: Vec3 | null }
  | { id: number; error: string };

const tiles = new Map<number, Placed>();

export function answer(ask: Ask, send: (reply: Reply, moved: ArrayBuffer[]) => void): void {
  const { id } = ask;
  const of = (slots: number[]) => slots.flatMap((s) => tiles.get(s) ?? []);
  try {
    if (ask.kind === 'read') {
      const tile = readSplats(ask.data);
      tiles.set(ask.slot, { ...tile, first: ask.slot * PER_TILE });
      const packed = tile.packed.slice(); // its own copy, as what is sent is gone here
      send({ id, packed }, [packed.buffer]);
    } else if (ask.kind === 'sort') {
      const order = farthestFirst(of(ask.slots), ask.eye, ask.view);
      send({ id, order }, [order.buffer]);
    } else {
      send({ id, place: meet(of(ask.slots), ask.from, ask.along) }, []);
    }
  } catch (error) {
    send({ id, error: error instanceof Error ? error.message : String(error) }, []);
  }
}
