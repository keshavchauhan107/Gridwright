/**
 * Draws a scene of gridwright-3d (3D Tiles) inside a MapLibre map, on its terrain and with its camera.
 *
 * Works without Angular. Tiles far away are shown in their coarse form, near ones in full detail as soon as that has
 * arrived. The bytes of a tile go to the graphics card unchanged; see gridwright-3d/docs/tiles.md for their layout.
 */
import type { CustomLayerInterface, CustomRenderMethodInput, Map as MapLibreMap } from 'maplibre-gl';

import { CORNER, ElementRef, Instances, Shape, Tile, Values, WIRE, readTile } from './glb';
import {
  Box, Mat4, Vec3, boxOnMap, depthPerUnit, distance, eye, mercatorPerMetre, multiply, outside, pixelsAtOne, placeOnMap, planes,
  regionBox, zoomTo,
} from './matrix';
import {
  Program, SOLID_FRAGMENT, SOLID_NUMBERS, SOLID_VERTEX, WIRE_FRAGMENT, WIRE_NUMBERS, WIRE_VERTEX, compile,
} from './shaders';

export type Rgb = readonly [number, number, number];

export interface SceneLayerOptions {
  id?: string;
  /** Loads a file of the scene: `tileset.json`, `parts.bin` or `t/….glb`. */
  load: (name: string, signal: AbortSignal) => Promise<ArrayBuffer>;
  /** Called when the scene or, after some attempts, a tile cannot be loaded. */
  onError?: (error: unknown) => void;
  /** Called once, from inside a frame: everything in view is there for the first time. */
  onReady?: () => void;
}

/** Colours by phase (none, A, B, C, neutral) and by surface (aluminium, covered, steel, copper, concrete, wood). */
const PHASES: Rgb[] = [[0.03, 0.034, 0.04], [0.7, 0.064, 0.004], [0.658, 0.371, 0.002], [0.012, 0.202, 0.672], [0.067, 0.078, 0.094]];
const SURFACES: Rgb[] = [
  [0.2, 0.21, 0.22], [0.018, 0.02, 0.024], [0.16, 0.17, 0.18], [0.32, 0.12, 0.04], [0.36, 0.35, 0.31], [0.19, 0.12, 0.06],
];

const VISIBLE_ERROR = 16; // pixels a coarse tile may be wrong before its detail is loaded
const FARTHEST = 6000; // metres; beyond, the lines of the map are enough
const AT_ONCE = 8; // requests
const KEEP = 260; // loaded tiles that are kept when they are out of view
const RETRY = [2000, 6000]; // milliseconds after which a tile that failed is asked for again
const PICK = 9; // pixels around the pointer that are searched
const STATE_WIDTH = 64;

interface TilesetJson {
  root: { children?: BlockJson[] };
}
interface NodeJson {
  boundingVolume: { region: number[] };
  content: { uri: string };
}
interface BlockJson extends NodeJson {
  geometricError: number;
  extras: { origin: [number, number, number] };
  children?: NodeJson[];
}

interface Drawing {
  vao: WebGLVertexArrayObject;
  count: number;
  offset: number;
  type: number;
  copies: number; // 0: not instanced
}
interface Loaded {
  tile: Tile;
  buffers: WebGLBuffer[];
  solids: Drawing[];
  wires: { vao: WebGLVertexArrayObject; count: number } | null;
  bytes: number;
  numbers: Map<string, number> | null;
  colours: WebGLTexture | null;
  painted: number; // version of the colours it was painted with
}
interface Node {
  uri: string;
  box: Box;
  onMap: Box; // the same in Mercator coordinates, with heights in metres
  state: 'idle' | 'loading' | 'failed';
  loaded: Loaded | null;
  failures: number;
  used: number; // frame in which it was needed last
}
/** A coarse tile, the fine tiles that replace it, and the frame they share. */
interface Block {
  origin: Vec3;
  error: number;
  coarse: Node;
  fine: Node[];
}
interface Shown {
  node: Node;
  matrix: Mat4;
}
interface Pick {
  x: number;
  y: number;
  done: (found: ElementRef | null) => void;
}
/** A picture beside the screen. */
interface Surface {
  frame: WebGLFramebuffer;
  depth: WebGLRenderbuffer;
  colour: WebGLTexture | null;
  width: number;
  height: number;
}

export const keyOf = (e: ElementRef): string => `${e.kind}/${e.kind === 'structure' ? '' : e.feeder}/${e.id}`;

export class SceneLayer implements CustomLayerInterface {
  readonly id: string;
  readonly type = 'custom' as const;
  readonly renderingMode = '3d' as const;
  /** What the last frame drew, for tests and measurements. */
  readonly stats = { frame: 0, tiles: 0, fine: 0, draws: 0, triangles: 0, segments: 0, loading: 0, loaded: 0, bytes: 0 };

  private map: MapLibreMap | null = null;
  private gl: WebGL2RenderingContext | null = null;
  private programs: { solid: Program; wire: Program; solidNumbers: Program; wireNumbers: Program } | null = null;
  private parts: { corners: WebGLBuffer; indices: WebGLBuffer } | null = null;
  private plain: WebGLTexture | null = null; // state of a tile without colours
  private target: Surface | null = null; // the numbers of the elements around a pixel
  private before: Surface | null = null; // how far away the ground and the buildings are, before the scene is drawn
  private hides: boolean | null = null; // whether this browser gives that away; null: not known yet
  private blocks: Block[] = [];
  private stop = new AbortController();
  private loading = 0;
  private ready = false;
  private picks: Pick[] = [];
  private shown: Shown[] = [];
  private pixels = 0; // that a metre covers at a distance of one metre
  private unit = 1; // depth of one metre in the matrices of this frame

  private selected = '';
  private hovered = '';
  private colours: ReadonlyMap<string, Rgb> | null = null;
  private version = 0;
  private hidden = 0;
  private byPhase = true;

  constructor(private readonly options: SceneLayerOptions) {
    this.id = options.id ?? 'scene-3d';
  }

  // -------------------------------------------------------------------- what the app can change
  select(element: ElementRef | null): void {
    this.change(() => (this.selected = element ? keyOf(element) : ''));
  }

  hover(element: ElementRef | null): void {
    const key = element ? keyOf(element) : '';
    if (key !== this.hovered) this.change(() => (this.hovered = key));
  }

  /** Colours for elements by `keyOf`, linear RGB; null shows everything as built. */
  paint(colours: ReadonlyMap<string, Rgb> | null): void {
    this.change(() => {
      this.colours = colours;
      this.version++;
    });
  }

  showLowVoltage(on: boolean): void {
    this.change(() => (this.hidden = on ? 0 : 2));
  }

  colourByPhase(on: boolean): void {
    this.change(() => (this.byPhase = on));
  }

  /** The element at a pixel of the map (CSS pixels), or null. */
  pick(x: number, y: number): Promise<ElementRef | null> {
    if (!this.map || !this.programs) return Promise.resolve(null);
    return new Promise((done) => {
      this.picks.push({ x, y, done });
      this.map!.triggerRepaint();
    });
  }

  private change(what: () => void): void {
    what();
    this.map?.triggerRepaint();
  }

  // -------------------------------------------------------------------- called by MapLibre
  onAdd(map: MapLibreMap, context: WebGLRenderingContext | WebGL2RenderingContext): void {
    if (!(context instanceof WebGL2RenderingContext)) throw new Error('The 3D view needs WebGL 2');
    const gl = (this.gl = context);
    this.map = map;
    this.stop = new AbortController();
    this.programs = {
      solid: compile(gl, SOLID_VERTEX, SOLID_FRAGMENT),
      wire: compile(gl, WIRE_VERTEX, WIRE_FRAGMENT),
      solidNumbers: compile(gl, SOLID_VERTEX, SOLID_NUMBERS),
      wireNumbers: compile(gl, WIRE_VERTEX, WIRE_NUMBERS),
    };
    this.plain = this.texture(1, 1, new Uint8Array(4));
    void this.open();
  }

  onRemove(): void {
    this.stop.abort();
    for (const node of this.nodes()) this.unload(node);
    const gl = this.gl;
    if (gl && this.programs) {
      for (const p of Object.values(this.programs)) gl.deleteProgram(p.program);
      gl.deleteTexture(this.plain);
      if (this.parts) [this.parts.corners, this.parts.indices].forEach((b) => gl.deleteBuffer(b));
      this.discard(this.target);
      this.discard(this.before);
    }
    this.picks.splice(0).forEach((p) => p.done(null));
    this.blocks = [];
    this.shown = [];
    this.map = this.gl = this.programs = this.parts = this.target = this.before = this.plain = null;
  }

  render(_: WebGLRenderingContext | WebGL2RenderingContext, args: CustomRenderMethodInput): void {
    const { gl, map, programs, parts } = this;
    if (!gl || !map || !programs || !parts) return;
    const [width, height] = [gl.drawingBufferWidth, gl.drawingBufferHeight];
    this.choose(args.defaultProjectionData.mainMatrix as ArrayLike<number>, width);
    if (!this.ready && !this.loading) {
      this.ready = true;
      this.options.onReady?.();
    }
    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LEQUAL);
    gl.depthMask(true);
    gl.colorMask(true, true, true, true);
    gl.disable(gl.STENCIL_TEST);
    gl.enable(gl.CULL_FACE);
    gl.cullFace(gl.BACK);
    gl.frontFace(gl.CCW);
    const stats = Object.assign(this.stats, { frame: this.stats.frame + 1, draws: 0, triangles: 0, segments: 0 });
    const ratio = width / Math.max(1, map.getCanvas().clientWidth);
    const picks = this.picks.splice(0).map((p) => ({ ...p, x: Math.floor(p.x * ratio), y: Math.floor(p.y * ratio) }));
    if (picks.length) this.keepDepth(picks, width, height);

    gl.disable(gl.BLEND);
    this.solids(programs.solid, this.shown, 0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.depthMask(false);
    gl.disable(gl.CULL_FACE);
    this.wires(programs.wire, this.shown, 0, width, height, 1.15 * ratio);
    gl.depthMask(true);
    if (picks.length) {
      const { draws, triangles, segments } = stats;
      for (const pick of picks) pick.done(this.find(pick, width, height, 3 * ratio));
      Object.assign(stats, { draws, triangles, segments });
    }
    gl.bindVertexArray(null);
    gl.useProgram(null);
  }

  // -------------------------------------------------------------------- which tiles
  private async open(): Promise<void> {
    const { signal } = this.stop;
    try {
      const [tileset, shapes] = await Promise.all([
        this.options.load('tileset.json', signal),
        this.options.load('parts.bin', signal),
      ]);
      const gl = this.gl;
      if (signal.aborted || !gl) return;
      this.parts = { corners: this.buffer(gl.ARRAY_BUFFER, shapes), indices: this.buffer(gl.ELEMENT_ARRAY_BUFFER, shapes) };
      this.blocks = blocksOf(JSON.parse(new TextDecoder().decode(tileset)) as TilesetJson);
      this.map?.triggerRepaint();
    } catch (error) {
      if (!signal.aborted) this.options.onError?.(error);
    }
  }

  private *nodes(): Generator<Node> {
    for (const block of this.blocks) {
      yield block.coarse;
      yield* block.fine;
    }
  }

  /** Decides what to draw in this frame, and asks for what is missing, nearest first. */
  private choose(main: ArrayLike<number>, width: number): void {
    const frame = this.stats.frame;
    const perMetre = mercatorPerMetre(this.map!.getCenter().lat);
    this.pixels = pixelsAtOne(main, width);
    this.unit = depthPerUnit(main) * perMetre;
    const view = planes(main).map(([a, b, c, d]) => [a, b, c * perMetre, d]);
    const [ex, ey, ez] = eye(main);
    const from: Vec3 = [ex / perMetre, ey / perMetre, ez / perMetre];
    const metres = (box: Box): number => {
      const [x0, y0, z0, x1, y1, z1] = box;
      return distance(from, [x0 / perMetre, y0 / perMetre, z0, x1 / perMetre, y1 / perMetre, z1]);
    };
    const wanted: { node: Node; distance: number }[] = [];
    this.shown = [];
    let fineCount = 0;
    const need = (node: Node, at: number) => {
      node.used = frame;
      if (!node.loaded && node.state === 'idle') wanted.push({ node, distance: at });
      return node.loaded !== null;
    };
    for (const block of this.blocks) {
      if (outside(view, block.coarse.onMap)) continue;
      const away = metres(block.coarse.onMap);
      if (away > FARTHEST) continue;
      const matrix = multiply(main, placeOnMap(block.origin, perMetre));
      const show = (node: Node) => this.shown.push({ node, matrix });
      if ((block.error * this.pixels) / Math.max(away, 1) > VISIBLE_ERROR && block.fine.length) {
        const near = block.fine.filter((n) => !outside(view, n.onMap));
        const ready = near.filter((n) => need(n, metres(n.onMap)));
        if (ready.length === near.length) {
          near.forEach(show);
          fineCount += near.length;
          continue;
        }
        if (!block.coarse.loaded) ready.forEach(show); // better a part of the detail than nothing
      }
      if (need(block.coarse, away)) show(block.coarse);
    }
    wanted.sort((a, b) => a.distance - b.distance);
    for (const { node } of wanted.slice(0, Math.max(0, AT_ONCE - this.loading))) void this.load(node);
    Object.assign(this.stats, { tiles: this.shown.length, fine: fineCount, loading: this.loading });
  }

  private async load(node: Node): Promise<void> {
    const { signal } = this.stop;
    node.state = 'loading';
    this.loading++;
    try {
      const data = await this.options.load(node.uri, signal);
      if (signal.aborted) return;
      node.loaded = this.upload(readTile(data));
      node.state = 'idle';
      this.stats.loaded++;
      this.stats.bytes += node.loaded.bytes;
      this.forget();
    } catch (error) {
      if (signal.aborted) return;
      node.state = 'failed';
      const wait = RETRY[node.failures++];
      if (wait === undefined) this.options.onError?.(error);
      else setTimeout(() => this.change(() => (node.state = 'idle')), wait);
    } finally {
      this.loading--;
      if (!signal.aborted) this.map?.triggerRepaint();
    }
  }

  /** Gives up the tiles that were out of view for the longest time. */
  private forget(): void {
    const loaded = [...this.nodes()].filter((n) => n.loaded);
    if (loaded.length <= KEEP) return;
    loaded.sort((a, b) => a.used - b.used);
    for (const node of loaded.slice(0, loaded.length - KEEP)) {
      if (node.used < this.stats.frame) this.unload(node);
    }
  }

  // -------------------------------------------------------------------- graphics card
  private buffer(target: number, data: ArrayBuffer): WebGLBuffer {
    const gl = this.gl!;
    const buffer = gl.createBuffer();
    gl.bindVertexArray(null);
    gl.bindBuffer(target, buffer);
    gl.bufferData(target, data, gl.STATIC_DRAW);
    return buffer;
  }

  private texture(width: number, height: number, data: Uint8Array): WebGLTexture {
    const gl = this.gl!;
    const texture = gl.createTexture();
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 4);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, data);
    for (const [name, value] of [
      [gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST],
      [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE],
    ]) gl.texParameteri(gl.TEXTURE_2D, name, value);
    return texture;
  }

  private surface(width: number, height: number, colour: WebGLTexture | null): Surface {
    const gl = this.gl!;
    const [frame, depth] = [gl.createFramebuffer(), gl.createRenderbuffer()];
    gl.bindRenderbuffer(gl.RENDERBUFFER, depth);
    gl.renderbufferStorage(gl.RENDERBUFFER, gl.DEPTH24_STENCIL8, width, height); // as the map: depth is only copied to the same format
    gl.bindFramebuffer(gl.FRAMEBUFFER, frame);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_STENCIL_ATTACHMENT, gl.RENDERBUFFER, depth);
    if (colour) gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, colour, 0);
    return { frame, depth, colour, width, height };
  }

  private discard(s: Surface | null): void {
    if (!s) return;
    this.gl!.deleteFramebuffer(s.frame);
    this.gl!.deleteRenderbuffer(s.depth);
    if (s.colour) this.gl!.deleteTexture(s.colour);
  }

  private upload(tile: Tile): Loaded {
    const gl = this.gl!;
    const own = this.buffer(gl.ARRAY_BUFFER, tile.data);
    const buffers = [own];
    const source = (v: Values) => (v.buffer ? this.parts!.corners : own);
    const attribute = (at: number, v: Values, size: number, type: number, extra = 0, whole = false, each = 0) => {
      gl.bindBuffer(gl.ARRAY_BUFFER, source(v));
      gl.enableVertexAttribArray(at);
      if (whole) gl.vertexAttribIPointer(at, size, type, v.stride, v.offset + extra);
      else gl.vertexAttribPointer(at, size, type, type !== gl.FLOAT, v.stride, v.offset + extra);
      gl.vertexAttribDivisor(at, each);
    };
    const solid = (shape: Shape | Instances): Drawing => {
      const vao = gl.createVertexArray();
      gl.bindVertexArray(vao);
      attribute(0, shape.corners, 3, gl.FLOAT);
      attribute(1, shape.corners, 3, gl.BYTE, CORNER.normal);
      attribute(2, shape.corners, 4, gl.UNSIGNED_BYTE, CORNER.colour);
      let [indices, offset] = [this.parts!.indices, shape.indices.offset];
      let copies = 0;
      if ('moves' in shape) {
        attribute(3, shape.moves, 3, gl.FLOAT, 0, false, 1);
        attribute(4, shape.turns, 4, gl.SHORT, 0, false, 1);
        attribute(5, shape.features, 1, gl.UNSIGNED_SHORT, 0, true, 1);
        copies = shape.moves.count;
      } else {
        attribute(5, shape.corners, 1, gl.UNSIGNED_SHORT, CORNER.feature, true);
        const size = shape.indices.count * (shape.wide ? 4 : 2);
        indices = gl.createBuffer();
        buffers.push(indices);
        gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, indices);
        gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, new Uint8Array(tile.data, offset, size), gl.STATIC_DRAW);
        offset = 0;
      }
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, indices);
      return { vao, count: shape.indices.count, offset, type: shape.wide ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, copies };
    };
    const solids = [...tile.instances.map(solid), ...(tile.solid ? [solid(tile.solid)] : [])];
    let wires: Loaded['wires'] = null;
    if (tile.wires) {
      const vao = gl.createVertexArray();
      gl.bindVertexArray(vao);
      const pairs = { ...tile.wires, stride: WIRE.size * 2 };
      attribute(0, pairs, 3, gl.FLOAT, 0, false, 1);
      attribute(1, pairs, 3, gl.FLOAT, WIRE.size, false, 1);
      attribute(2, pairs, 4, gl.UNSIGNED_BYTE, WIRE.look, true, 1);
      attribute(3, pairs, 1, gl.UNSIGNED_SHORT, WIRE.feature, true, 1);
      wires = { vao, count: tile.wires.count / 2 };
    }
    gl.bindVertexArray(null);
    gl.bindBuffer(gl.ARRAY_BUFFER, null);
    return { tile, buffers, solids, wires, bytes: tile.data.byteLength, numbers: null, colours: null, painted: 0 };
  }

  private unload(node: Node): void {
    const { gl } = this;
    const { loaded } = node;
    node.loaded = null;
    if (!gl || !loaded) return;
    this.stats.loaded--;
    this.stats.bytes -= loaded.bytes;
    loaded.buffers.forEach((b) => gl.deleteBuffer(b));
    loaded.solids.forEach((d) => gl.deleteVertexArray(d.vao));
    if (loaded.wires) gl.deleteVertexArray(loaded.wires.vao);
    if (loaded.colours) gl.deleteTexture(loaded.colours);
  }

  /** Number of an element inside a tile, or -1. */
  private number(loaded: Loaded, key: string): number {
    if (!key) return -1;
    loaded.numbers ??= new Map(loaded.tile.elements().map((e, i) => [keyOf(e), i]));
    return loaded.numbers.get(key) ?? -1;
  }

  /** The texture with the colours of a tile's elements, made again when the colours changed. */
  private stateOf(loaded: Loaded): WebGLTexture {
    if (loaded.painted !== this.version) {
      loaded.painted = this.version;
      if (loaded.colours) this.gl!.deleteTexture(loaded.colours);
      loaded.colours = null;
      if (this.colours) {
        const elements = loaded.tile.elements();
        const height = Math.max(1, Math.ceil(elements.length / STATE_WIDTH));
        const data = new Uint8Array(STATE_WIDTH * height * 4);
        elements.forEach((e, i) => {
          const c = this.colours!.get(keyOf(e));
          if (c) data.set([c[0] * 255, c[1] * 255, c[2] * 255, 255], i * 4);
        });
        loaded.colours = this.texture(STATE_WIDTH, height, data);
      }
    }
    return loaded.colours ?? this.plain!;
  }

  // -------------------------------------------------------------------- drawing
  private prepare(p: Program, loaded: Loaded, matrix: Mat4, index: number): void {
    const gl = this.gl!;
    gl.uniformMatrix4fv(p.uniforms['uMatrix'], false, Float32Array.from(matrix));
    if (p.uniforms['uTile']) gl.uniform1i(p.uniforms['uTile'], index);
    if (p.uniforms['uSelected']) gl.uniform1i(p.uniforms['uSelected'], this.number(loaded, this.selected));
    if (p.uniforms['uHovered']) gl.uniform1i(p.uniforms['uHovered'], this.number(loaded, this.hovered));
    if (p.uniforms['uState']) {
      const state = this.stateOf(loaded);
      gl.activeTexture(gl.TEXTURE0);
      gl.bindTexture(gl.TEXTURE_2D, state);
    }
  }

  private solids(p: Program, shown: Shown[], first: number): void {
    const { gl, stats } = this;
    if (!gl) return;
    gl.useProgram(p.program);
    if (p.uniforms['uState']) gl.uniform1i(p.uniforms['uState'], 0);
    gl.vertexAttrib3f(3, 0, 0, 0); // shapes that are not instances: not moved, not turned
    gl.vertexAttrib4f(4, 0, 0, 0, 1);
    shown.forEach(({ node, matrix }, i) => {
      if (!node.loaded?.solids.length) return;
      this.prepare(p, node.loaded, matrix, first + i);
      for (const d of node.loaded.solids) {
        gl.bindVertexArray(d.vao);
        if (d.copies) gl.drawElementsInstanced(gl.TRIANGLES, d.count, d.type, d.offset, d.copies);
        else gl.drawElements(gl.TRIANGLES, d.count, d.type, d.offset);
        stats.draws++;
        stats.triangles += (d.count / 3) * (d.copies || 1);
      }
    });
  }

  private wires(p: Program, shown: Shown[], first: number, width: number, height: number, thinnest: number): void {
    const { gl, stats } = this;
    if (!gl) return;
    gl.useProgram(p.program);
    const u = p.uniforms;
    if (u['uState']) {
      gl.uniform1i(u['uState'], 0);
      gl.uniform3fv(u['uPhases'], PHASES.flat());
      gl.uniform3fv(u['uSurfaces'], SURFACES.flat());
      gl.uniform1i(u['uByPhase'], this.byPhase ? 1 : 0);
    }
    gl.uniform2f(u['uView'], width, height);
    gl.uniform1f(u['uThinnest'], thinnest);
    gl.uniform1i(u['uHidden'], this.hidden);
    gl.uniform1f(u['uPixels'], this.pixels * this.unit);
    gl.uniform1f(u['uNear'], 0.1 * this.unit);
    gl.uniform1f(u['uFar'], FARTHEST * this.unit);
    shown.forEach(({ node, matrix }, i) => {
      if (!node.loaded?.wires) return;
      this.prepare(p, node.loaded, matrix, first + i);
      gl.bindVertexArray(node.loaded.wires.vao);
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, node.loaded.wires.count);
      stats.draws++;
      stats.segments += node.loaded.wires.count;
    });
  }

  // -------------------------------------------------------------------- what is at a pixel
  /** Copies the depth of the map around some pixels, while it does not know the scene yet: what a building or a hill
   *  hides cannot be pointed at. */
  private keepDepth(picks: readonly Pick[], width: number, height: number): void {
    const gl = this.gl!;
    if (this.hides === false) return;
    const screen = gl.getParameter(gl.FRAMEBUFFER_BINDING) as WebGLFramebuffer | null;
    if (this.before?.width !== width || this.before.height !== height) {
      this.discard(this.before);
      this.before = this.surface(width, height, null);
    }
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, screen);
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.before.frame);
    gl.disable(gl.SCISSOR_TEST);
    if (this.hides === null) gl.getError(); // of others
    for (const pick of picks) {
      const [x, y] = corner(pick, height); // the same place in both, as the screen has several samples per pixel
      gl.blitFramebuffer(x, y, x + PICK, y + PICK, x, y, x + PICK, y + PICK, gl.DEPTH_BUFFER_BIT, gl.NEAREST);
    }
    this.hides ??= !gl.getError();
    gl.bindFramebuffer(gl.FRAMEBUFFER, screen);
  }

  /** Draws the numbers of the elements around a pixel into a small picture and reads them back. */
  private find(pick: Pick, width: number, height: number, thinnest: number): ElementRef | null {
    const { gl, programs } = this;
    if (!gl || !programs) return null;
    const screen = gl.getParameter(gl.FRAMEBUFFER_BINDING) as WebGLFramebuffer | null;
    const view = gl.getParameter(gl.VIEWPORT) as Int32Array;
    this.target ??= this.surface(PICK, PICK, this.texture(PICK, PICK, new Uint8Array(PICK * PICK * 4)));
    gl.bindFramebuffer(gl.FRAMEBUFFER, this.target.frame);
    gl.viewport(0, 0, PICK, PICK);
    gl.disable(gl.BLEND);
    gl.disable(gl.SCISSOR_TEST);
    gl.depthMask(true);
    gl.clearColor(0, 0, 0, 0);
    gl.clearDepth(1);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    if (this.hides) {
      const [x, y] = corner(pick, height);
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, this.before!.frame);
      gl.blitFramebuffer(x, y, x + PICK, y + PICK, 0, 0, PICK, PICK, gl.DEPTH_BUFFER_BIT, gl.NEAREST);
      gl.bindFramebuffer(gl.READ_FRAMEBUFFER, this.target.frame);
    }
    const around = this.shown
      .map((s) => ({ ...s, matrix: zoomTo(s.matrix, pick.x + 0.5, pick.y + 0.5, PICK, width, height) }))
      .filter((s) => !outside(planes(s.matrix), s.node.box));
    gl.enable(gl.CULL_FACE);
    this.solids(programs.solidNumbers, around, 1);
    gl.disable(gl.CULL_FACE);
    this.wires(programs.wireNumbers, around, 1, PICK, PICK, thinnest);
    const seen = new Uint8Array(PICK * PICK * 4);
    gl.readPixels(0, 0, PICK, PICK, gl.RGBA, gl.UNSIGNED_BYTE, seen);
    gl.bindFramebuffer(gl.FRAMEBUFFER, screen);
    gl.viewport(view[0], view[1], view[2], view[3]);

    let best: { away: number; tile: number; feature: number } | null = null;
    for (let i = 0; i < PICK * PICK; i++) {
      const [a, b, c, d] = seen.subarray(i * 4, i * 4 + 4);
      const tile = c + d * 256;
      if (!tile) continue;
      const away = Math.hypot((i % PICK) - (PICK - 1) / 2, Math.floor(i / PICK) - (PICK - 1) / 2);
      if (!best || away < best.away) best = { away, tile, feature: a + b * 256 - 1 };
    }
    return best ? (around[best.tile - 1].node.loaded?.tile.elements()[best.feature] ?? null) : null;
  }
}

/** The lower left one of the pixels around one, counted from below as the graphics card does. */
const corner = ({ x, y }: { x: number; y: number }, height: number): [number, number] =>
  [x - (PICK - 1) / 2, height - 1 - y - (PICK - 1) / 2];

function blocksOf(tileset: TilesetJson): Block[] {
  const node = (json: NodeJson, origin: Vec3): Node => {
    const box = regionBox(json.boundingVolume.region, origin);
    return { uri: json.content.uri, box, onMap: boxOnMap(box, origin), state: 'idle', loaded: null, failures: 0, used: 0 };
  };
  return (tileset.root.children ?? []).map((json) => {
    const { origin } = json.extras;
    const coarse = node(json, origin);
    const fine = (json.children ?? []).map((c) => node(c, origin));
    return { origin, error: json.geometricError, coarse, fine };
  });
}
