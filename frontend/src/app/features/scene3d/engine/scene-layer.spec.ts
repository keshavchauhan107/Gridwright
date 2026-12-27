import type { CustomRenderMethodInput, Map as MapLibreMap } from 'maplibre-gl';

import { camera, names, tile, tileset } from './fixtures/riverside';
import { ElementRef, readTile } from './glb';
import { Vec3 } from './matrix';
import { SceneLayer, SceneLayerOptions, keyOf } from './scene-layer';

/** A graphics card that only counts: enough to test what is loaded, drawn and given back. */
class FakeGl {
  drawingBufferWidth = 800;
  drawingBufferHeight = 800;
  readonly alive = new Set<object>();
  /** What reading the picture of the element numbers gives back. */
  picture: number[] = [];
  /** Copies between pictures (from x, y to x, y) and drawings of conductors, in their order. */
  readonly work: string[] = [];

  constructor() {
    return new Proxy(this, {
      get: (target, name: string) => {
        if (name in target) return target[name as keyof FakeGl];
        if (/^[A-Z0-9_]+$/.test(name)) return name.length; // some number for every constant
        if (name.startsWith('create')) return () => target.made();
        if (name.startsWith('delete')) return (o: object) => target.alive.delete(o);
        return () => undefined;
      },
    });
  }
  private made(): object {
    const o = {};
    this.alive.add(o);
    return o;
  }
  getProgramParameter = () => 1;
  getActiveUniform = () => ({ name: 'uMatrix' });
  getUniformLocation = () => ({});
  getParameter = () => new Int32Array(4);
  readPixels = (...args: unknown[]) => (args[6] as Uint8Array).set(this.picture);
  blitFramebuffer = (...[x, y, , , toX, toY]: number[]) => this.work.push(`copy ${x},${y} to ${toX},${toY}`);
  drawArraysInstanced = () => this.work.push('draw');
}

const STREET: Vec3 = [-49.9995, -20, 1003];
const NEAR = camera([-49.9995, -20.0008, 1040], STREET);
const FAR = camera([-49.9995, -20.02, 1900], STREET); // 2.2 km away
const AWAY = camera([-49.9995, -20.0008, 1040], [-49.9995, -20.01, 1000]); // turned round

const flush = () => new Promise((done) => setTimeout(done));

describe('SceneLayer', () => {
  const real = globalThis.WebGL2RenderingContext;
  let gl: FakeGl;
  let asked: string[];
  let waiting: Map<string, { resolve: (data: ArrayBuffer) => void; reject: (error: unknown) => void }>;
  let repaint: ReturnType<typeof vi.fn>;
  let map: MapLibreMap;

  beforeEach(() => {
    globalThis.WebGL2RenderingContext = FakeGl as unknown as typeof WebGL2RenderingContext;
    gl = new FakeGl();
    asked = [];
    waiting = new Map();
    repaint = vi.fn();
    map = {
      getCenter: () => ({ lng: STREET[0], lat: STREET[1] }),
      getCanvas: () => ({ clientWidth: 800 }),
      triggerRepaint: repaint,
    } as unknown as MapLibreMap;
  });
  afterEach(() => (globalThis.WebGL2RenderingContext = real));

  const load = (name: string) => {
    asked.push(name);
    if (name === 'tileset.json') return Promise.resolve(new TextEncoder().encode(JSON.stringify(tileset)).buffer as ArrayBuffer);
    if (name === 'parts.bin') return Promise.resolve(new ArrayBuffer(16));
    return new Promise<ArrayBuffer>((resolve, reject) => waiting.set(name, { resolve, reject }));
  };
  const added = async (options: Partial<SceneLayerOptions> = {}) => {
    const layer = new SceneLayer({ load, ...options });
    layer.onAdd(map, gl as unknown as WebGL2RenderingContext);
    await flush();
    return layer;
  };
  const draw = (layer: SceneLayer, main = NEAR) =>
    layer.render(gl as unknown as WebGL2RenderingContext,
      { defaultProjectionData: { mainMatrix: main } } as unknown as CustomRenderMethodInput);
  const arrive = async (which: (name: string) => boolean = () => true) => {
    for (const [name, { resolve }] of [...waiting]) {
      if (!which(name)) continue;
      waiting.delete(name);
      resolve(tile(name));
    }
    await flush();
  };
  const fine = (name: string) => name.startsWith('t/17');

  it('loads only the coarse tiles from far', async () => {
    const layer = await added();
    draw(layer, FAR);
    expect(asked.filter((n) => n.startsWith('t/')).sort()).toEqual(names.filter((n) => !fine(n)));
    await arrive();
    draw(layer, FAR);
    expect(layer.stats).toMatchObject({ tiles: 2, fine: 0 });
    expect(layer.stats.segments).toBeGreaterThan(50);
  });

  it('shows the coarse tile until all of its detail is there, then only the detail', async () => {
    const layer = await added();
    draw(layer);
    expect(asked.some(fine)).toBe(true);
    await arrive((n) => !fine(n));
    draw(layer);
    expect(layer.stats).toMatchObject({ tiles: 2, fine: 0 });
    await arrive();
    draw(layer);
    expect(layer.stats).toMatchObject({ tiles: 2, fine: 1 }); // the eastern part is too far away to need detail
    expect(asked.filter(fine)).toEqual(['t/17-47331-72970.glb']);
  });

  it('asks for the nearest tile first, and for every tile once', async () => {
    const layer = await added();
    draw(layer);
    draw(layer);
    const tiles = asked.filter((n) => n.startsWith('t/'));
    expect(new Set(tiles).size).toBe(tiles.length);
    expect(tiles[0]).toBe('t/17-47331-72970.glb'); // the viewer stands before the western part
  });

  it('draws nothing and loads nothing that is out of sight', async () => {
    const layer = await added();
    draw(layer, AWAY);
    expect(layer.stats.tiles).toBe(0);
    expect(asked.some((n) => n.startsWith('t/'))).toBe(false);
  });

  it('asks again for a tile that cannot be loaded, reports it in the end, and shows the rest', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const onError = vi.fn();
    const layer = await added({ onError });
    draw(layer, FAR);
    const [name] = waiting.keys();
    const refuse = async () => {
      waiting.get(name)!.reject(new Error('503'));
      waiting.delete(name);
      await arrive();
      draw(layer, FAR);
    };
    await refuse();
    expect(layer.stats.tiles).toBe(1);
    for (const attempt of [2, 3]) {
      await vi.advanceTimersByTimeAsync(7000);
      draw(layer, FAR);
      expect(asked.filter((n) => n === name)).toHaveLength(attempt);
      expect(onError).not.toHaveBeenCalled();
      await refuse();
    }
    await vi.advanceTimersByTimeAsync(60_000);
    draw(layer, FAR);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(asked.filter((n) => n === name)).toHaveLength(3);
    vi.useRealTimers();
  });

  it('says once when everything in view is there', async () => {
    const onReady = vi.fn();
    const layer = await added({ onReady });
    draw(layer, FAR);
    expect(onReady).not.toHaveBeenCalled();
    await arrive();
    draw(layer, FAR);
    draw(layer, NEAR);
    expect(onReady).toHaveBeenCalledTimes(1);
  });

  it('is ready at once when nothing of it is in view', async () => {
    const onReady = vi.fn();
    draw(await added({ onReady }), AWAY);
    expect(onReady).toHaveBeenCalledTimes(1);
  });

  it('tells which element is at a pixel', async () => {
    const layer = await added();
    draw(layer, FAR);
    await arrive();
    draw(layer, FAR);
    const [first] = names;
    const elements = readTile(tile(first)).elements();
    const wanted = elements.findIndex((e) => e.id === 'transformer:T1');
    const number = (feature: number, tileNumber: number) => [(feature + 1) & 255, (feature + 1) >> 8, tileNumber, 0];
    // the middle of the 9 x 9 pixels is empty; the transformer is next to it, a pole further away
    gl.picture = Array.from({ length: 81 }, (_, i) => (i === 41 ? number(wanted, 1) : i === 2 ? number(0, 1) : [0, 0, 0, 0])).flat();
    const found = layer.pick(400, 400);
    draw(layer, FAR);
    expect(await found).toEqual({ kind: 'device', id: 'transformer:T1', feeder: 'RVS-01' });
    gl.picture = [];
    const nothing = layer.pick(10, 10);
    draw(layer, FAR);
    expect(await nothing).toBeNull();
  });

  it('hides from the pointer what the map has drawn in front of it', async () => {
    const layer = await added();
    draw(layer, FAR);
    await arrive();
    gl.work.length = 0;
    void layer.pick(100, 200);
    draw(layer, FAR);
    // the depth of ground and buildings: around the pixel, counted from below, before the scene is drawn over them
    expect(gl.work.slice(0, 4)).toEqual(['copy 96,595 to 96,595', 'draw', 'draw', 'copy 96,595 to 0,0']);
    gl.work.length = 0;
    draw(layer, FAR);
    expect(gl.work).toEqual(['draw', 'draw']); // only when someone asks
  });

  it('still answers when the browser does not give away the depth of the map', async () => {
    const errors = [0, 1282]; // the second one is of the copy
    Object.assign(gl, { getError: () => errors.shift() ?? 0 });
    const layer = await added();
    draw(layer, FAR);
    await arrive();
    gl.work.length = 0;
    for (let i = 0; i < 2; i++) {
      const found = layer.pick(100, 200);
      draw(layer, FAR);
      expect(await found).toBeNull();
    }
    expect(gl.work.filter((w) => w.startsWith('copy'))).toEqual(['copy 96,595 to 96,595']); // tried once
  });

  it('answers at once when it is not on a map', async () => {
    expect(await new SceneLayer({ load }).pick(1, 1)).toBeNull();
  });

  it('draws again when the selection or the colours change', async () => {
    const layer = await added();
    repaint.mockClear();
    const pole: ElementRef = { kind: 'structure', id: 'P1', feeder: '' };
    layer.select(pole);
    layer.hover(pole);
    layer.hover(pole); // no change
    layer.paint(new Map([[keyOf(pole), [1, 0, 0]]]));
    layer.showLowVoltage(false);
    expect(repaint).toHaveBeenCalledTimes(4);
  });

  it('gives back everything it made', async () => {
    const layer = await added();
    draw(layer);
    await arrive();
    layer.paint(new Map());
    draw(layer);
    const pending = layer.pick(1, 1);
    draw(layer);
    const last = layer.pick(1, 1);
    expect(gl.alive.size).toBeGreaterThan(20);
    layer.onRemove();
    expect([...gl.alive]).toEqual([]);
    expect(await pending).toBeNull();
    expect(await last).toBeNull(); // no one waits for ever
  });

  it('can be put on a new map after it was removed', async () => {
    const layer = await added();
    draw(layer, FAR);
    await arrive();
    layer.onRemove();
    asked = [];
    layer.onAdd(map, gl as unknown as WebGL2RenderingContext);
    await flush();
    draw(layer, FAR);
    await arrive();
    draw(layer, FAR);
    expect(layer.stats.tiles).toBe(2);
  });
});
