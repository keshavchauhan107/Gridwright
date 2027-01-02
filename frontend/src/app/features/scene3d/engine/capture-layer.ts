/**
 * Draws captures of gridwright-3d (photographed places as Gaussian splats, 3D Tiles) inside a MapLibre map.
 *
 * Works without Angular, as SceneLayer does, and lies below it: the model of the network is drawn over the photographs.
 * A capture is a tree of tiles, each coarser than what is below it. In every frame those are chosen that show most within
 * a number of splats this device can draw. A worker reads them and brings the splats into order, farthest first; until it
 * has done so for a new view, the last order is drawn. The splats get their own picture, which is then laid over the map.
 * So it can be small while the camera moves, and is made once when the camera rests.
 */
import type { CustomLayerInterface, CustomRenderMethodInput, Map as MapLibreMap } from 'maplibre-gl';

import {
  Box, Mat4, Vec3, depthPerUnit, distance, eye, inverse, mercatorPerMetre, metresToPlace, multiply, outside, pixelsAtOne,
  placeOnMap, planes, shareInside as inside, transform,
} from './matrix';
import { Program, compile } from './shaders';
import {
  COVER_VERTEX, DEPTH_FRAGMENT, EDGES, LIMIT_FRAGMENT, PICTURE_FRAGMENT, SPLAT_FRAGMENT, SPLAT_VERTEX,
} from './splat-shaders';
import { PER_TILE, WORDS } from './splat-tiles';
import type { Ask, Reply } from './splat-work';

/** Where a capture is and which way it lies. */
export interface CaptureOnMap {
  id: string;
  /** Longitude, latitude and height of its origin. */
  origin: Vec3;
  /** Degrees anticlockwise, seen from above. */
  turn: number;
  scale: number;
  /** The ground it covers, a convex outline: metres east and north of its origin before it is turned, anticlockwise. */
  area: readonly (readonly [number, number])[];
}
export interface CaptureLayerOptions {
  id?: string;
  /** Loads a file of a capture: `tileset.json` or `t/….glb`. */
  load: (capture: string, name: string, signal: AbortSignal) => Promise<ArrayBuffer>;
  /** Starts splat.worker.ts. */
  worker: () => Worker;
  /** Called when a capture or, after some attempts, a tile of it cannot be loaded. */
  onError?: (error: unknown) => void;
}
/** A place that a capture shows. */
export interface Met {
  capture: string;
  /** Metres from the origin of the capture before it is turned and scaled: east, north, up. */
  at: Vec3;
  /** Longitude, latitude, height. */
  place: Vec3;
}

/** What is drawn while the camera moves: the part of the screen's width and height that is worked out, and splats. */
const LEVELS = [
  [0.4, 120_000], [0.5, 200_000], [0.5, 300_000], [0.7, 400_000], [1, 600_000], [1, 1_000_000],
] as const;
const AT_REST = 1_000_000; // splats once the camera stands still
const TOO_SLOW = 45; // milliseconds per frame at which less is drawn
const FAST = 21; // and at which more is tried
const REST = 160; // milliseconds without a movement after which the camera rests
const NEWS = 250; // milliseconds between pictures of a resting camera while tiles arrive
const SOFT = 1.5; // pixels that the cubes of a coarse tile may cover before its details are shown
const SLOTS = 160; // tiles on the graphics card, half a megabyte each
const IN_VIEW = 120; // tiles at most; the others wait for the next view
const SIDE = 128; // splats per row of a slot
const AT_ONCE = 6; // requests
const RETRY = [2000, 6000]; // milliseconds after which a tile that failed is asked for again
const FARTHEST = 4000; // metres

interface TileJson {
  boundingVolume: { box: number[] };
  geometricError: number;
  content: { uri: string };
  children?: TileJson[];
  extras: { count: number };
}
interface Node {
  capture: Capture;
  uri: string;
  count: number;
  error: number;
  box: Box; // in the frame of the capture: x east, y up, z south
  children: Node[];
  state: 'idle' | 'loading' | 'failed';
  slot: number; // -1: not on the graphics card
  failures: number;
  used: number; // frame in which it was needed last
}
/** The tiles of a view and the view itself, which the order of the splats depends on. */
interface Order {
  slots: number[];
  eye: Vec3;
  view: number[][];
}
interface Capture {
  on: CaptureOnMap;
  edges: Float32Array;
  root: Node;
  numbers: WebGLBuffer;
  vao: WebGLVertexArrayObject;
  count: number;
  shown: Order | null;
  asked: Order | null;
  matrix: Mat4;
  eye: Vec3;
}
interface Picture {
  frame: WebGLFramebuffer;
  colour: WebGLTexture;
  away: WebGLTexture;
  depth: WebGLRenderbuffer;
  width: number;
  height: number;
}

export class CaptureLayer implements CustomLayerInterface {
  readonly id: string;
  readonly type = 'custom' as const;
  readonly renderingMode = '3d' as const;
  /** What the last frame drew, for tests and measurements. `soft`: pixels that the coarsest cubes cover. */
  readonly stats = { frame: 0, splats: 0, tiles: 0, soft: 0, part: 1, level: 2, pictures: 0, loaded: 0, loading: 0, sorts: 0 };

  private map: MapLibreMap | null = null;
  private gl: WebGL2RenderingContext | null = null;
  private programs: Record<'splat' | 'limit' | 'picture' | 'depth', Program> | null = null;
  private tiles: WebGLTexture | null = null;
  private blank: WebGLVertexArrayObject | null = null;
  private ground: { frame: WebGLFramebuffer; texture: WebGLTexture; width: number; height: number } | null = null;
  private picture: Picture | null = null;
  private range: Float32Array | null = null; // of the depth values of the map, which depends on its layers
  private worker: Worker | null = null;
  private answers = new Map<number, (reply: Reply) => void>();
  private asked = 0;
  private stop = new AbortController();

  private wanted: readonly CaptureOnMap[] = [];
  private captures: Capture[] = [];
  private inView: Capture[] = [];
  private slots: (Node | null)[] = [];
  private opacity = 1;
  private last: ArrayLike<number> = []; // the matrix of the last frame
  private finished = ''; // the view that the picture shows
  private news = -1; // and with which orders of splats
  private orders = 0;
  private moved = 0; // when the camera did
  private painted = 0; // when the picture was made
  private sorted = 0; // when the last order was asked for
  private frames = 0; // of the present movement, and how long they took
  private span = 0;
  private patience = 10_000; // milliseconds until more is tried again after it was too slow
  private raise = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private readonly options: CaptureLayerOptions) {
    this.id = options.id ?? 'captures-3d';
  }

  // -------------------------------------------------------------------- what the app can change
  /** Shows these captures and no others. One that is shown already only moves to its new place. */
  show(captures: readonly CaptureOnMap[]): void {
    this.wanted = captures;
    if (!this.gl) return;
    const ids = new Set(captures.map((c) => c.id));
    for (const c of this.captures.filter((x) => !ids.has(x.on.id))) this.drop(c);
    this.captures = this.captures.filter((c) => ids.has(c.on.id));
    for (const on of captures) {
      const shown = this.captures.find((c) => c.on.id === on.id);
      if (shown) Object.assign(shown, { on, edges: edgesOf(on.area) });
      else void this.open(on);
    }
    this.finished = '';
    this.map?.triggerRepaint();
  }

  /** How much of the photographs is seen, 0 to 1. Behind faint ones the model shows. */
  fade(opacity: number): void {
    this.opacity = opacity;
    this.map?.triggerRepaint();
  }

  /** What the captures show at a pixel of the map (CSS pixels), or null. */
  async pick(x: number, y: number): Promise<Met | null> {
    const canvas = this.map?.getCanvas();
    if (!canvas || this.opacity === 0) return null;
    const at = [(2 * x) / canvas.clientWidth - 1, 1 - (2 * y) / canvas.clientHeight];
    const hits = await Promise.all(this.inView.map(async ({ on, matrix, eye: from, shown }) => {
      const to = transform(inverse(matrix), [at[0], at[1], 1]);
      const way = to.map((v, i) => v - from[i]);
      const long = Math.hypot(...way);
      const along = way.map((v) => v / long) as unknown as Vec3;
      const reply = await this.ask({ kind: 'meet', id: 0, slots: shown?.slots ?? [], from, along });
      if (!('place' in reply) || !reply.place) return null;
      const [east, up, south] = reply.place;
      const away = Math.hypot(...reply.place.map((v, i) => v - from[i])) * on.scale;
      return { away, met: { capture: on.id, at: [east, -south, up] as Vec3, place: metresToPlace(on.origin, transform(lying(on), reply.place)) } };
    }));
    return hits.filter((h) => h !== null).sort((a, b) => a.away - b.away)[0]?.met ?? null;
  }

  // -------------------------------------------------------------------- called by MapLibre
  onAdd(map: MapLibreMap, context: WebGLRenderingContext | WebGL2RenderingContext): void {
    if (!(context instanceof WebGL2RenderingContext)) throw new Error('The 3D view needs WebGL 2');
    const gl = (this.gl = context);
    if (!gl.getExtension('EXT_color_buffer_float') && !gl.getExtension('EXT_color_buffer_half_float')) {
      this.gl = null;
      this.options.onError?.(new Error('This device cannot draw captures'));
      return;
    }
    this.map = map;
    this.stop = new AbortController();
    this.programs = {
      splat: compile(gl, SPLAT_VERTEX, SPLAT_FRAGMENT),
      limit: compile(gl, COVER_VERTEX, LIMIT_FRAGMENT),
      picture: compile(gl, COVER_VERTEX, PICTURE_FRAGMENT),
      depth: compile(gl, COVER_VERTEX, DEPTH_FRAGMENT),
    };
    this.blank = gl.createVertexArray();
    this.tiles = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D_ARRAY, this.tiles);
    gl.texStorage3D(gl.TEXTURE_2D_ARRAY, 1, gl.RGBA32UI, (SIDE * WORDS) / 4, PER_TILE / SIDE, SLOTS);
    sampled(gl, gl.TEXTURE_2D_ARRAY, gl.NEAREST);
    this.slots = Array<null>(SLOTS).fill(null);
    this.worker = this.options.worker();
    this.worker.onmessage = ({ data }: MessageEvent<Reply>) => {
      const done = this.answers.get(data.id);
      this.answers.delete(data.id);
      done?.(data);
    };
    map.on('styledata', this.newStyle);
    this.show(this.wanted);
  }

  onRemove(): void {
    this.stop.abort();
    clearTimeout(this.timer);
    this.map?.off('styledata', this.newStyle);
    this.worker?.terminate();
    this.answers.clear();
    const { gl } = this;
    if (gl) {
      for (const p of Object.values(this.programs ?? {})) gl.deleteProgram(p.program);
      for (const c of this.captures) this.drop(c);
      gl.deleteTexture(this.tiles);
      gl.deleteVertexArray(this.blank);
      this.discard();
    }
    this.captures = [];
    this.inView = [];
    this.map = this.gl = this.programs = this.tiles = this.blank = this.worker = null;
  }

  private readonly newStyle = () => (this.range = null);

  render(_: WebGLRenderingContext | WebGL2RenderingContext, args: CustomRenderMethodInput): void {
    const { gl, map, programs } = this;
    if (!gl || !map || !programs) return;
    const main = args.defaultProjectionData.mainMatrix as ArrayLike<number>;
    this.range ??= gl.getParameter(gl.DEPTH_RANGE) as Float32Array;
    const [width, height] = [gl.drawingBufferWidth, gl.drawingBufferHeight];
    const resting = this.watch(main);
    const [part, splats] = resting ? [1, AT_REST] : LEVELS[this.stats.level];
    this.stats.frame++;
    this.stats.part = part;
    this.choose(main, width, splats);
    if (!this.inView.length || this.opacity === 0) return;
    const view = [part, width, height, ...Array.from(main)].join();
    const now = performance.now();
    if (view === this.finished && now - this.painted < NEWS) {
      if (this.news !== this.orders || !map.areTilesLoaded()) this.soon(NEWS);
    } else if (view !== this.finished || this.news !== this.orders || !map.areTilesLoaded()) {
      this.paint(Math.ceil(width * part), Math.ceil(height * part), width, height);
      [this.finished, this.news, this.painted] = [view, this.orders, now];
    }
    this.overlay(width, height);
    gl.bindVertexArray(null);
    gl.useProgram(null);
  }

  /** Whether the camera rests. While it moves, tells from the time between frames what this device can draw. */
  private watch(main: ArrayLike<number>): boolean {
    const now = performance.now();
    const same = this.last.length > 0 && Array.from(main).every((v, i) => v === this.last[i]);
    this.last = Array.from(main);
    if (same) {
      this.frames = this.span = 0;
      return now - this.moved >= REST;
    }
    // the first frames of a movement still draw what was made for the resting camera
    if (now - this.moved < 1000 && this.stats.splats < 1.3 * LEVELS[this.stats.level][1]) {
      this.frames++;
      this.span += now - this.moved;
    }
    this.moved = now;
    if (this.frames >= 10 && this.span > 400) {
      const each = this.span / this.frames; // the mean: frames often come in bursts
      if (each > TOO_SLOW && this.stats.level > 0) {
        this.stats.level--;
        this.raise = now + this.patience;
        this.patience *= 2;
      } else if (each < FAST && this.stats.level < LEVELS.length - 1 && now > this.raise) {
        this.stats.level++;
      }
      this.frames = this.span = 0;
    }
    this.soon(REST + 20);
    return false;
  }

  /** Has the map drawn again after a while, however often that is asked for. */
  private soon(wait: number): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.map?.triggerRepaint(), wait);
  }

  // -------------------------------------------------------------------- captures
  private async open(on: CaptureOnMap): Promise<void> {
    const { signal } = this.stop;
    try {
      const data = await this.options.load(on.id, 'tileset.json', signal);
      const { gl } = this;
      const still = this.wanted.find((c) => c.id === on.id);
      if (signal.aborted || !gl || !still || this.captures.some((c) => c.on.id === on.id)) return;
      const { root } = JSON.parse(new TextDecoder().decode(data)) as { root: TileJson };
      const [numbers, vao] = [gl.createBuffer(), gl.createVertexArray()];
      gl.bindVertexArray(vao);
      gl.bindBuffer(gl.ARRAY_BUFFER, numbers);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribIPointer(0, 1, gl.UNSIGNED_INT, 0, 0);
      gl.vertexAttribDivisor(0, 1);
      gl.bindVertexArray(null);
      const capture = {
        on: still, edges: edgesOf(still.area), numbers, vao, count: 0, shown: null, asked: null,
        matrix: new Float64Array(16), eye: [0, 0, 0],
      } as unknown as Capture;
      capture.root = nodeOf(root, capture);
      this.captures.push(capture);
      this.map?.triggerRepaint();
    } catch (error) {
      if (!signal.aborted) this.options.onError?.(error);
    }
  }

  private drop(capture: Capture): void {
    this.slots.forEach((node, slot) => {
      if (node?.capture !== capture) return;
      if (node.slot >= 0) this.stats.loaded--;
      this.slots[slot] = null;
    });
    this.gl?.deleteBuffer(capture.numbers);
    this.gl?.deleteVertexArray(capture.vao);
  }

  // -------------------------------------------------------------------- which tiles
  /** Decides what to show with so many splats, and asks for what is missing. */
  private choose(main: ArrayLike<number>, width: number, splats: number): void {
    const { stats } = this;
    const perMetre = mercatorPerMetre(this.map!.getCenter().lat);
    const open: { node: Node; soft: number }[] = [];
    const missing: Node[] = [];
    const views = new Map<Capture, { view: number[][]; pixels: number }>();
    let count = 0;
    const need = (node: Node): boolean => {
      node.used = stats.frame;
      if (node.slot < 0 && node.state === 'idle') missing.push(node);
      return node.slot >= 0;
    };
    const add = (node: Node) => {
      const cubes = (node.error * views.get(node.capture)!.pixels) / Math.max(distance(node.capture.eye, node.box), 0.5);
      open.push({ node, soft: node.children.length ? cubes : 0 });
      count += seen(node);
    };
    const seen = (node: Node) => node.count * inside(views.get(node.capture)!.view, node.box);
    for (const capture of this.captures) {
      const { on, root } = capture;
      capture.matrix = multiply(main, multiply(placeOnMap(on.origin, perMetre), lying(on)));
      capture.eye = eye(capture.matrix);
      const view = planes(capture.matrix, 1.15); // more than the screen shows, as the order comes a moment later
      if (outside(view, root.box) || distance(capture.eye, root.box) * on.scale > FARTHEST) {
        capture.shown = null;
        continue;
      }
      views.set(capture, { view, pixels: pixelsAtOne(capture.matrix, width) });
      need(root);
      add(root);
    }
    for (;;) {
      const worst = open.reduce((a, b) => (b.soft > a.soft ? b : a), { node: null as Node | null, soft: SOFT });
      if (!worst.node) break;
      const { view } = views.get(worst.node.capture)!;
      const near = worst.node.children.filter((c) => !outside(view, c.box));
      if (open.length + near.length > IN_VIEW) break;
      if (count + near.reduce((sum, c) => sum + seen(c), -seen(worst.node)) > splats) break;
      if (near.filter(need).length < near.length) {
        worst.soft = 0; // stays as it is until all of them are there
        continue;
      }
      count -= seen(worst.node);
      open.splice(open.indexOf(worst as (typeof open)[0]), 1);
      near.forEach(add);
    }
    for (const node of missing.slice(0, Math.max(0, AT_ONCE - stats.loading))) void this.load(node);
    const now = performance.now();
    const wait = stats.loading > 0 && now - this.moved >= REST && now - this.sorted < NEWS; // more is on its way
    if (wait) this.soon(NEWS);
    for (const [capture, { view }] of wait ? [] : views) {
      const slots = open.filter((o) => o.node.capture === capture && o.node.slot >= 0).map((o) => o.node.slot);
      void this.sort(capture, { slots: slots.sort((a, b) => a - b), eye: capture.eye, view });
    }
    this.inView = [...views.keys()].filter((c) => c.shown?.slots.length);
    this.inView.sort((a, b) => distance(b.eye, b.root.box) - distance(a.eye, a.root.box));
    stats.soft = Math.max(0, ...open.map((o) => o.soft));
    stats.splats = this.inView.reduce((sum, c) => sum + c.count, 0);
    stats.tiles = this.inView.reduce((sum, c) => sum + c.shown!.slots.length, 0);
  }

  private async load(node: Node): Promise<void> {
    const slot = this.room();
    if (slot < 0) return;
    const { signal } = this.stop;
    this.slots[slot] = node;
    node.state = 'loading';
    this.stats.loading++;
    try {
      const data = await this.options.load(node.capture.on.id, node.uri, signal);
      if (signal.aborted || this.slots[slot] !== node) return;
      const reply = await this.ask({ kind: 'read', id: 0, slot, data }, [data]);
      if (signal.aborted || this.slots[slot] !== node) return;
      if (!('packed' in reply)) throw new Error('error' in reply ? reply.error : 'The worker gave no answer');
      const gl = this.gl!;
      const rows = Math.ceil(reply.packed.length / WORDS / SIDE);
      const whole = new Uint32Array(rows * SIDE * WORDS);
      whole.set(reply.packed);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D_ARRAY, this.tiles);
      gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
      gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
      gl.texSubImage3D(gl.TEXTURE_2D_ARRAY, 0, 0, 0, slot, (SIDE * WORDS) / 4, rows, 1, gl.RGBA_INTEGER, gl.UNSIGNED_INT, whole);
      node.slot = slot;
      node.state = 'idle';
      this.stats.loaded++;
    } catch (error) {
      if (signal.aborted) return;
      if (this.slots[slot] === node) this.slots[slot] = null;
      node.state = 'failed';
      const wait = RETRY[node.failures++];
      if (wait === undefined) this.options.onError?.(error);
      else setTimeout(() => { node.state = 'idle'; this.map?.triggerRepaint(); }, wait);
    } finally {
      this.stats.loading--;
      if (!signal.aborted) this.map?.triggerRepaint();
    }
  }

  /** A slot that is free, or that of the tile that was not needed for the longest time; -1 if all are in use. */
  private room(): number {
    const free = this.slots.indexOf(null);
    if (free >= 0) return free;
    const drawn = new Set(this.captures.flatMap((c) => [...(c.shown?.slots ?? []), ...(c.asked?.slots ?? [])]));
    const idle = this.slots.filter((n) => n!.slot >= 0 && n!.used < this.stats.frame && !drawn.has(n!.slot)) as Node[];
    if (!idle.length) return -1;
    const oldest = idle.reduce((a, b) => (b.used < a.used ? b : a));
    const { slot } = oldest;
    oldest.slot = -1;
    this.slots[slot] = null;
    this.stats.loaded--;
    return slot;
  }

  // -------------------------------------------------------------------- the worker
  private ask(message: Ask, moved: ArrayBuffer[] = []): Promise<Reply> {
    const id = ++this.asked;
    return new Promise((done) => {
      this.answers.set(id, done);
      this.worker!.postMessage({ ...message, id }, moved);
    });
  }

  /** Has the splats of a view put in order, unless that is done or an order for another view is on its way. */
  private async sort(capture: Capture, wanted: Order): Promise<void> {
    if (capture.asked || alike(capture.shown, wanted)) return;
    capture.asked = wanted;
    this.sorted = performance.now();
    const reply = await this.ask({ kind: 'sort', id: 0, ...wanted });
    capture.asked = null;
    const { gl } = this;
    if (!gl || !this.captures.includes(capture) || !('order' in reply)) return;
    this.stats.sorts++;
    this.orders++;
    capture.shown = wanted;
    capture.count = reply.order.length;
    gl.bindVertexArray(null);
    gl.bindBuffer(gl.ARRAY_BUFFER, capture.numbers);
    gl.bufferData(gl.ARRAY_BUFFER, reply.order, gl.DYNAMIC_DRAW);
    this.map?.triggerRepaint();
  }

  // -------------------------------------------------------------------- drawing
  /** Makes the picture of the splats. */
  private paint(width: number, height: number, full: number, high: number): void {
    const gl = this.gl!;
    const picture = this.pictureOf(width, height);
    this.keepGround(full, high);
    this.stats.pictures++;
    gl.bindFramebuffer(gl.FRAMEBUFFER, picture.frame);
    gl.viewport(0, 0, width, height);
    gl.disable(gl.SCISSOR_TEST);
    gl.disable(gl.STENCIL_TEST);
    gl.disable(gl.CULL_FACE);
    gl.enable(gl.DEPTH_TEST);
    gl.depthRange(0, 1);
    gl.colorMask(true, true, true, true);
    gl.clearBufferfv(gl.COLOR, 0, [0, 0, 0, 0]);
    gl.clearBufferfv(gl.COLOR, 1, [0, 0, 0, 0]);
    for (const capture of this.inView) {
      this.limit(this.programs!.limit, capture);
      this.splats(this.programs!.splat, capture, picture);
    }
    gl.depthRange(this.range![0], this.range![1]);
  }

  /** Lets the ground and the buildings of the map hide what is behind them, but not in the area of the capture. */
  private limit({ program, uniforms: u }: Program, capture: Capture): void {
    const gl = this.gl!;
    gl.useProgram(program);
    this.bind(0, this.ground!.texture);
    gl.uniform1i(u['uGround'], 0);
    gl.uniformMatrix4fv(u['uBack'], false, Float32Array.from(inverse(capture.matrix)));
    gl.uniform3fv(u['uEdges'], capture.edges);
    gl.uniform1i(u['uEdgeCount'], capture.edges.length / 3);
    gl.uniform2fv(u['uRange'], this.range!);
    gl.disable(gl.BLEND);
    gl.colorMask(false, false, false, false);
    gl.depthMask(true);
    gl.depthFunc(gl.ALWAYS);
    gl.bindVertexArray(this.blank);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    gl.colorMask(true, true, true, true);
    gl.depthFunc(gl.LEQUAL);
  }

  private splats({ program, uniforms: u }: Program, capture: Capture, picture: Picture): void {
    const gl = this.gl!;
    gl.useProgram(program);
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D_ARRAY, this.tiles);
    gl.uniform1i(u['uSplats'], 0);
    gl.uniformMatrix4fv(u['uMatrix'], false, Float32Array.from(capture.matrix));
    gl.uniform3fv(u['uEye'], capture.eye);
    gl.uniform2f(u['uHalf'], picture.width / 2, picture.height / 2);
    gl.uniform1f(u['uUnit'], depthPerUnit(capture.matrix));
    gl.uniform1f(u['uScale'], capture.on.scale);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.depthMask(false);
    gl.bindVertexArray(capture.vao);
    gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, capture.count);
  }

  /** Lays the picture over the map, and its depth, so that the model can stand in front of it and behind it. */
  private overlay(width: number, height: number): void {
    const gl = this.gl!;
    const { picture, depth } = this.programs!;
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, width, height);
    gl.disable(gl.CULL_FACE);
    gl.disable(gl.DEPTH_TEST);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.bindVertexArray(this.blank);
    this.bind(0, this.picture!.colour);
    gl.useProgram(picture.program);
    gl.uniform1i(picture.uniforms['uColour'], 0);
    gl.uniform1f(picture.uniforms['uOpacity'], this.opacity);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    gl.enable(gl.DEPTH_TEST);
    if (this.opacity < 0.7) return; // what is behind shows through
    this.bind(1, this.picture!.away);
    const u = depth.uniforms;
    const { matrix: m, on } = this.inView[0];
    const unit = depthPerUnit(m);
    const share = (m[2] * m[3] + m[6] * m[7] + m[10] * m[11]) / unit ** 2; // of the third row in the fourth
    gl.useProgram(depth.program);
    gl.uniform1i(u['uColour'], 0);
    gl.uniform1i(u['uAway'], 1);
    gl.uniform2f(u['uDepth'], share, ((m[14] - share * m[15]) / unit) * on.scale);
    gl.uniform2fv(u['uRange'], this.range!);
    gl.disable(gl.BLEND);
    gl.colorMask(false, false, false, false);
    gl.depthMask(true);
    gl.depthFunc(gl.ALWAYS);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    gl.colorMask(true, true, true, true);
    gl.depthFunc(gl.LEQUAL);
  }

  // -------------------------------------------------------------------- pictures beside the screen
  private bind(unit: number, texture: WebGLTexture): void {
    const gl = this.gl!;
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, texture);
  }

  private texture(format: number, width: number, height: number, filter: number): WebGLTexture {
    const gl = this.gl!;
    const texture = gl.createTexture();
    this.bind(0, texture);
    gl.texStorage2D(gl.TEXTURE_2D, 1, format, width, height);
    sampled(gl, gl.TEXTURE_2D, filter);
    return texture;
  }

  /** Copies how far away everything on the screen is; the screen itself cannot be read while it is drawn on. */
  private keepGround(width: number, height: number): void {
    const gl = this.gl!;
    if (this.ground?.width !== width || this.ground.height !== height) {
      if (this.ground) {
        gl.deleteFramebuffer(this.ground.frame);
        gl.deleteTexture(this.ground.texture);
      }
      // the format of the map: depth is only copied to the same one
      const [frame, texture] = [gl.createFramebuffer(), this.texture(gl.DEPTH24_STENCIL8, width, height, gl.NEAREST)];
      gl.bindFramebuffer(gl.FRAMEBUFFER, frame);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.TEXTURE_2D, texture, 0);
      gl.clearBufferfi(gl.DEPTH_STENCIL, 0, 1, 0); // where copying is not possible, nothing hides the splats
      this.ground = { frame, texture, width, height };
    }
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, null);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.ground.frame);
    gl.disable(gl.SCISSOR_TEST);
    gl.blitFramebuffer(0, 0, width, height, 0, 0, width, height, gl.DEPTH_BUFFER_BIT, gl.NEAREST);
  }

  private pictureOf(width: number, height: number): Picture {
    if (this.picture?.width === width && this.picture.height === height) return this.picture;
    this.discardPicture();
    const gl = this.gl!;
    const [frame, depth] = [gl.createFramebuffer(), gl.createRenderbuffer()];
    const colour = this.texture(gl.RGBA8, width, height, gl.LINEAR);
    const away = this.texture(gl.R16F, width, height, gl.NEAREST);
    gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH_COMPONENT24, width, height);
    gl.bindFramebuffer(gl.FRAMEBUFFER, frame);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, colour, 0);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT1, gl.TEXTURE_2D, away, 0);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth);
    gl.drawBuffers([gl.COLOR_ATTACHMENT0, gl.COLOR_ATTACHMENT1]);
    return (this.picture = { frame, colour, away, depth, width, height });
  }

  private discardPicture(): void {
    const { gl, picture } = this;
    if (!gl || !picture) return;
    gl.deleteFramebuffer(picture.frame);
    gl.deleteTexture(picture.colour);
    gl.deleteTexture(picture.away);
    gl.deleteRenderbuffer(picture.depth);
    this.picture = null;
  }

  private discard(): void {
    this.discardPicture();
    if (this.ground) {
      this.gl!.deleteFramebuffer(this.ground.frame);
      this.gl!.deleteTexture(this.ground.texture);
    }
    this.ground = null;
    this.finished = '';
  }
}

function sampled(gl: WebGL2RenderingContext, target: number, filter: number): void {
  for (const name of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(target, name, filter);
  for (const name of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(target, name, gl.CLAMP_TO_EDGE);
}

/** Turns and scales a capture, in the frame of its splats (x east, y up, z south). */
function lying({ turn, scale }: CaptureOnMap): Mat4 {
  const a = (turn * Math.PI) / 180;
  const [c, s] = [Math.cos(a) * scale, Math.sin(a) * scale];
  return Float64Array.of(c, 0, -s, 0, 0, scale, 0, 0, s, 0, c, 0, 0, 0, 0, 1);
}

function nodeOf(json: TileJson, capture: Capture): Node {
  const [x, y, z, hx, , , , hy, , , , hz] = json.boundingVolume.box; // of 3D Tiles: z is up
  return {
    capture, uri: json.content.uri, count: json.extras.count, error: json.geometricError,
    box: [x - hx, z - hz, -y - hy, x + hx, z + hz, -y + hy],
    children: (json.children ?? []).map((c) => nodeOf(c, capture)), state: 'idle', slot: -1, failures: 0, used: 0,
  };
}

/** For each side of a convex outline: its inner normal and distance, in the frame of the splats. */
function edgesOf(area: CaptureOnMap['area']): Float32Array {
  return Float32Array.from(area.slice(0, EDGES).flatMap(([x, y], i, all) => {
    const [x2, y2] = all[(i + 1) % all.length];
    const long = Math.hypot(x2 - x, y2 - y) || 1;
    const [nx, ny] = [-(y2 - y) / long, (x2 - x) / long];
    return [nx, -ny, -(nx * x + ny * y)];
  }));
}

/** Whether an order still holds: the same tiles, seen from the same place in the same direction. */
function alike(a: Order | null, b: Order): boolean {
  return !!a && a.slots.length === b.slots.length && a.slots.every((s, i) => s === b.slots[i])
    && Math.hypot(...a.eye.map((v, i) => v - b.eye[i])) < 0.02
    && a.view.every((plane, i) => {
      const [p, q] = [plane, b.view[i]].map((v) => v.slice(0, 3).map((x) => x / Math.hypot(v[0], v[1], v[2])));
      return Math.hypot(...p.map((x, k) => x - q[k])) < 0.005;
    });
}
