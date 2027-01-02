import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of } from 'rxjs';

import { ApiService } from '../../core/api.service';
import type { FeatureCollection, TreeNode } from '../../core/models';
import { MAP_DETAIL_LIMIT, MapCommand, MapViewport, WorkspaceStore } from '../../core/workspace.store';
import { Captures } from './captures';
import { CaptureLayer, CaptureOnMap, Met } from './engine/capture-layer';
import { ElementRef } from './engine/glb';
import { SceneLayer, SceneLayerOptions } from './engine/scene-layer';
import { CaptureInfo, Clearance, Match, Placement, SceneApi, SceneInfo } from './scene-api';
import { SceneViewComponent } from './scene-view.component';

/** MapLibre without a graphics card: remembers what it was told. */
class FakeMap {
  static last: FakeMap;
  readonly layers: SceneLayer[] = [];
  readonly data: Record<string, FeatureCollection> = {};
  readonly moves: { center: [number, number]; zoom: number; pitch?: number; bearing?: number; duration: number; offset: [number, number] }[] = [];
  removed = false;
  styled = false;
  coarser = false; // the ground towards the horizon
  readonly visible: Record<string, unknown> = {};
  private readonly listeners: [string, (e: unknown) => void][] = [];
  private readonly canvas = document.createElement('canvas');

  constructor(readonly options: { center: [number, number]; zoom: number; pitch: number }) {
    FakeMap.last = this;
    setTimeout(() => {
      this.styled = true;
      this.fire('style.load');
    });
  }
  on = (name: string, listener: (e: unknown) => void) => this.listeners.push([name, listener]);
  fire = (name: string, e?: unknown) => this.listeners.filter(([n]) => n === name).forEach(([, listener]) => listener(e));
  getCanvas = () => this.canvas;
  getContainer = () => ({ clientWidth: 1000 });
  addLayer = (l: SceneLayer, before?: string) => {
    const at = this.layers.findIndex((x) => x.id === before);
    this.layers.splice(at < 0 ? this.layers.length : at, 0, l);
  };
  getLayer = () => ({});
  removeLayer = (id: string) => this.layers.splice(this.layers.findIndex((l) => l.id === id), 1);
  getSource = (id: string) => ({ setData: (d: FeatureCollection) => (this.data[id] = d) });
  getCenter = () => new FakeLngLat(...this.options.center);
  getBounds = () => ({ getWest: () => -51, getSouth: () => -21, getEast: () => -49, getNorth: () => -19 });
  getZoom = () => this.options.zoom;
  bearing = 0;
  getBearing = () => this.bearing;
  pitch = 65;
  getPitch = () => this.pitch;
  isMoving = () => false;
  easeTo = (to: FakeMap['moves'][number]) => void this.moves.push(to);
  cameraForBounds = ([[w, s], [e, n]]: number[][]) => ({ center: new FakeLngLat((w + e) / 2, (s + n) / 2), zoom: 15 });
  queryRenderedFeatures = () => [] as unknown[];
  addControl = () => undefined;
  readonly filters: Record<string, unknown> = {};
  setFilter = (id: string, filter: unknown) => (this.filters[id] = filter);
  readonly grounds: unknown[] = [];
  setTerrain = (t: unknown) => this.grounds.push(t);
  addSource = () => undefined;
  removeSource = () => undefined;
  setLayoutProperty = (id: string, _: string, value: unknown) => (this.visible[id] = value);
  setSourceTileLodParams = () => (this.coarser = this.styled); // MapLibre applies it to the sources there are
  remove = () => (this.removed = true);
}
class FakeLngLat {
  constructor(readonly lng: number, readonly lat: number) {}
  static convert = (at: [number, number] | FakeLngLat) => (at instanceof FakeLngLat ? at : new FakeLngLat(...at));
  distanceTo = (other: FakeLngLat) => Math.hypot(this.lng - other.lng, this.lat - other.lat) * 111_000;
  toArray = () => [this.lng, this.lat];
}
vi.mock('maplibre-gl', () => ({ default: { Map: FakeMap, LngLat: FakeLngLat, AttributionControl: class {} } }));

const line = (id: string, feeder: string, x: number, devices: string[]) =>
  ({ type: 'Feature', id: `section:${id}`, geometry: { type: 'LineString', coordinates: [[x, -20], [x + 0.0078125, -20]] },
    properties: { layer: 'section', id, feeder, devices, conductor: devices[0].split(':')[0] } });
const maps: Record<string, FeatureCollection> = {
  'RVS-01': { type: 'FeatureCollection', bbox: null, properties: {}, features: [line('S1', 'RVS-01', -50, ['overhead_line:L1'])] } as never,
  'RVS-02': { type: 'FeatureCollection', bbox: null, properties: {}, features: [line('S2', 'RVS-02', -49.984375, ['cable:C2'])] } as never,
};
const settle = async (ms = 0) => {
  for (let i = 0; i < 4; i++) await new Promise((done) => setTimeout(done, i ? 0 : ms));
};

describe('SceneViewComponent', () => {
  let store: WorkspaceStore;
  let commands: MapCommand[];
  let fixture: ComponentFixture<SceneViewComponent>;
  let opened: string[][];
  let open: (feeders: string[], onBuild: (previous?: string) => void) => Promise<SceneInfo>;
  let under: ElementRef | null;
  let flat: MapViewport | null; // where the 2D map looks
  let photographed: CaptureInfo[];
  let placed: unknown[];

  beforeEach(async () => {
    flat = { center: [-49.96875, -20.001], zoom: 13, bbox: [-50.1, -20.1, -49.9, -19.9] };
    photographed = [];
    placed = [];
    opened = [];
    open = (feeders) => Promise.resolve({ id: feeders.join('+'), status: 'done' });
    under = null;
    vi.spyOn(SceneLayer.prototype, 'pick').mockImplementation(() => Promise.resolve(under));
    const scenes: Partial<SceneApi> = {
      terrain: () => Promise.resolve(null),
      open: (feeders, _, onBuild) => {
        opened.push(feeders);
        return open(feeders, onBuild);
      },
      scene: (id) => (id === 'gone' ? Promise.reject(new Error('No such scene')) : Promise.resolve({ id, status: 'done' })),
      clearances: () => new Promise(() => undefined), // still measuring
      captures: () => Promise.resolve([...photographed]),
      placeCapture: (id: string, where: object, save: boolean) => {
        placed.push([where, save]);
        const placement = { lon: -50, lat: -20, height: 1, turn: 2, scale: 1, by: 'points', points: [], ...where } as Placement;
        return Promise.resolve({ ...photographed.find((c) => c.id === id)!, placement });
      },
      element: (_, e) => Promise.resolve({ ...e, lonlat: [-50, -20], height_m: 11, facts: { height_above_ground_m: 9.3 }, derived: [] }),
    };
    globalThis.localStorage?.clear();
    TestBed.configureTestingModule({
      providers: [
        { provide: ApiService, useValue: { geojson: (code: string) => of(maps[code] ?? { ...maps['RVS-01'], features: [] }) } },
        { provide: SceneApi, useValue: scenes },
      ],
    });
    store = TestBed.inject(WorkspaceStore);
    commands = [];
    store.mapCommands.subscribe((c) => commands.push(c));
    store.overview.set({ ...maps['RVS-01'], features: [...maps['RVS-01'].features, ...maps['RVS-02'].features] });
    store.mapSelection.set(new Set(['RVS-02', 'RVS-01']));
  });
  afterEach(() => vi.restoreAllMocks());

  const start = async () => {
    fixture = TestBed.createComponent(SceneViewComponent);
    fixture.componentRef.setInput('from', () => flat);
    fixture.autoDetectChanges();
    await vi.waitFor(() => expect(text('scene-note') ?? '').not.toContain('Opening'));
    return FakeMap.last;
  };
  const click = async (map: FakeMap, on: ElementRef | null) => {
    under = on;
    map.fire('click', { point: { x: 10, y: 10 }, lngLat: { lng: -50, lat: -20 } });
    await settle();
  };
  const text = (id: string) => (fixture.nativeElement as HTMLElement).querySelector(`[data-testid=${id}]`)?.textContent?.trim();

  it('opens the ticked feeders in the street nearest to the 2D map, and hands its place back', async () => {
    const map = await start();
    expect(opened).toEqual([['RVS-01', 'RVS-02']]);
    expect(map.options).toMatchObject({ center: [-49.9765625, -20], zoom: 17.5, pitch: 65 });
    expect(map.layers.map((l) => l.id)).toEqual(['scene-RVS-01+RVS-02']);
    expect(text('scene-note')).toBeUndefined();
    fixture.destroy();
    expect(map.removed).toBe(true);
    expect(commands).toEqual([{ kind: 'look', center: [-49.9765625, -20], zoom: 17.5 }]);
  });

  it('shows buildings unless they were switched off, also before', async () => {
    const map = await start();
    expect(map.coarser).toBe(true);
    expect(map.visible['buildings']).toBe('visible');
    fixture.componentRef.setInput('panel', 'settings');
    await settle();
    const box = [...(fixture.nativeElement as HTMLElement).querySelectorAll('label')].find((l) => l.textContent?.includes('Buildings'))!;
    box.click();
    await settle();
    expect(map.visible['buildings']).toBe('none');
    fixture.destroy();
    expect((await start()).visible['buildings']).toBe('none');
  });

  it('opens in the middle of the feeders when the 2D map is not there yet or shows the whole world', async () => {
    flat = null;
    expect((await start()).options).toMatchObject({ center: [-49.9921875, -20], zoom: 17.5, pitch: 65 });
    fixture.destroy();
    flat = { center: [0, 20], zoom: 1.5, bbox: [-180, -80, 180, 80] };
    expect((await start()).options.center).toEqual([-49.9921875, -20]);
  });

  it('opens at the open feeder, or at the selected device', async () => {
    await store.focusFeeder('RVS-01', 'geo', false);
    expect((await start()).options.center).toEqual([-49.9921875, -20]);
    fixture.destroy();
    store.selected.set({ type: 'overhead_line', id: 'L1' });
    expect((await start()).options).toMatchObject({ center: [-49.99609375, -20], zoom: 18.5 });
  });

  it('opens where the app was asked to go before the view was there', async () => {
    fixture = TestBed.createComponent(SceneViewComponent);
    fixture.componentRef.setInput('at', [-49.95, -20.01]);
    fixture.autoDetectChanges();
    await settle();
    expect(FakeMap.last.options).toMatchObject({ center: [-49.95, -20.01], zoom: 18, pitch: 65 });
  });

  it('stays in the street the 2D map shows', async () => {
    flat = { center: [-49.98, -20.0002], zoom: 18, bbox: [-49.99, -20.002, -49.97, -19.998] };
    expect((await start()).options).toMatchObject({ center: [-49.98, -20.0002], zoom: 18 });
  });

  it('goes to the network as soon as it is known where that is', async () => {
    const overview = store.overview();
    store.overview.set(null);
    open = async (feeders) => {
      store.overview.set(overview);
      return { id: feeders.join('+'), status: 'done' };
    };
    const map = await start();
    expect(map.options.pitch).toBe(0);
    expect(map.moves).toEqual([{ center: [-49.9765625, -20], zoom: 17.5, pitch: 65, duration: 0, offset: [-0, 0] }]);
  });

  it('stands as it should where it has gone to, unless the user has moved on', async () => {
    const map = await start();
    const fly = (lon: number) => {
      store.mapCommands.next({ kind: 'fly', lonlat: [lon, -20] });
      map.pitch = 20; // lifted out of a hill that was not there
    };
    fly(-49.98);
    map.fire('idle');
    expect(map.moves.at(-1)).toEqual({ zoom: 18, pitch: 65, duration: 300 });
    map.fire('idle');
    expect(map.moves).toHaveLength(2);
    map.pitch = 65;
    fly(-49.99);
    map.fire('movestart', { originalEvent: {} });
    map.fire('idle');
    expect(map.moves).toHaveLength(3);
  });

  it('selects what is clicked for the whole app, also of another feeder', async () => {
    await store.focusFeeder('RVS-01', 'geo', false);
    const map = await start();
    const select = vi.spyOn(SceneLayer.prototype, 'select');
    await click(map, { kind: 'section', id: 'S1', feeder: 'RVS-01' });
    expect(store.selected()).toEqual({ type: 'overhead_line', id: 'L1' });
    expect(select).toHaveBeenLastCalledWith({ kind: 'section', id: 'S1', feeder: 'RVS-01' });
    await click(map, { kind: 'device', id: 'transformer:T9', feeder: 'RVS-02' });
    expect(store.activeFeeder()).toBe('RVS-02');
    expect(store.selected()).toEqual({ type: 'transformer', id: 'T9' });
    expect(commands).toEqual([]); // the camera stays
    await click(map, null);
    expect(store.selected()).toBeNull();
  });

  it('shows the measures of a pole, which has no properties in the app', async () => {
    await store.focusFeeder('RVS-01', 'geo', false);
    const map = await start();
    store.selected.set({ type: 'overhead_line', id: 'L1' });
    await click(map, { kind: 'structure', id: 'P-7', feeder: '' });
    expect(store.selected()).toBeNull();
    expect(text('scene-element')).toContain('P-7');
    expect(text('scene-element')).toContain('9.3 m');
    store.selected.set({ type: 'overhead_line', id: 'L1' }); // e.g. by the assistant
    await settle();
    expect(text('scene-element')).toContain('S1');
    store.selected.set(null);
    await settle();
    expect(text('scene-element')).toBeUndefined();
  });

  it('looks at a finding of the clearance check from the side, and marks its place until the check is closed', async () => {
    const map = await start();
    const f = { element: { kind: 'lv_segment', id: 'V7', feeder: 'RVS-01' }, lonlat: [-49.99, -20], span_m: 42, direction_deg: 100, text: 'too low',
      distance_m: 4, required_m: 5.5 } as Clearance;
    const marks = () => map.data['network'].features.filter((m) => m.properties['kind'] === 'marker').map((m) => m.properties['label']);
    const view = fixture.componentInstance as unknown as { measure(f: Clearance | null): void };
    fixture.componentRef.setInput('panel', 'clearances');
    await settle();
    view.measure(f);
    await settle();
    expect(map.moves.at(-1)).toMatchObject({ center: [-49.99, -20], pitch: 76, bearing: 10 }); // the shorter turn: not 190
    expect(map.moves.at(-1)!.zoom).toBeCloseTo(Math.log2((78_271.5 * Math.cos(Math.PI / 9)) / 0.1), 6); // 10 cm per pixel
    expect(marks()).toEqual(['too low']);
    expect(text('scene-element')).toContain('V7');
    map.bearing = 170;
    view.measure({ ...f, span_m: 900 });
    expect(map.moves.at(-1)).toMatchObject({ bearing: 190, zoom: 17 });
    fixture.componentRef.setInput('panel', null);
    await settle();
    expect(marks()).toEqual([]);
  });

  it('opens a new scene after an edit, and keeps the present one until that is drawn', async () => {
    const map = await start();
    let ready: SceneLayerOptions['onReady'];
    open = () => Promise.resolve({ id: 'edited', status: 'done' });
    store.networkVersion.update((v) => v + 1);
    store.networkVersion.update((v) => v + 1);
    await settle(700);
    expect(opened).toHaveLength(2);
    expect(map.layers.map((l) => l.id)).toEqual(['scene-RVS-01+RVS-02', 'scene-edited']);
    ready = (map.layers[1] as unknown as { options: SceneLayerOptions }).options.onReady;
    ready!();
    await settle();
    expect(map.layers.map((l) => l.id)).toEqual(['scene-edited']);
  });

  it('shows how the feeders were before while their new scene is built', async () => {
    let done: (s: SceneInfo) => void;
    open = (_, onBuild) => {
      onBuild('before');
      return new Promise((resolve) => (done = resolve));
    };
    const map = await start();
    await settle();
    expect(map.layers.map((l) => l.id)).toEqual(['scene-before']);
    expect(text('scene-note')).toContain('Updating');
    done!({ id: 'now', status: 'done' });
    await settle();
    expect(map.layers.map((l) => l.id)).toEqual(['scene-before', 'scene-now']); // until the new one is drawn
    expect(text('scene-note')).toBeUndefined();
  });

  it('shows the last scene at once when it is opened again, while the app puts the new order together', async () => {
    await start();
    fixture.destroy();
    let done: (s: SceneInfo) => void;
    open = () => new Promise((resolve) => (done = resolve)); // edited meanwhile: no answer for seconds
    const map = await start();
    expect(map.layers.map((l) => l.id)).toEqual(['scene-RVS-01+RVS-02']);
    expect(text('scene-note')).toContain('Updating');
    done!({ id: 'now', status: 'done' });
    await settle();
    expect(map.layers.map((l) => l.id)).toEqual(['scene-RVS-01+RVS-02', 'scene-now']);
    expect(text('scene-note')).toBeUndefined();
  });

  it('waits for the new scene when the one before is gone', async () => {
    let done: (s: SceneInfo) => void;
    open = (_, onBuild) => {
      onBuild('gone');
      return new Promise((resolve) => (done = resolve));
    };
    const map = await start();
    await settle();
    expect(map.layers).toEqual([]);
    expect(text('scene-note')).toContain('Building 2 feeders');
    done!({ id: 'now', status: 'done' });
    await settle();
    expect(map.layers.map((l) => l.id)).toEqual(['scene-now']);
  });

  it('says what is wrong, and tries again', async () => {
    open = () => Promise.reject(new Error('The 3D service is not running'));
    const map = await start();
    expect(text('scene-note')).toContain('The 3D service is not running');
    open = (feeders) => Promise.resolve({ id: feeders.join('+'), status: 'done' });
    (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>('[data-testid=scene-note] button')!.click();
    await settle();
    expect(text('scene-note')).toBeUndefined();
    expect(map.layers).toHaveLength(1);
  });

  it('asks for ticks when nothing is ticked', async () => {
    store.mapSelection.set(new Set());
    await start();
    expect(opened).toEqual([]);
    expect(text('scene-note')).toContain('Tick feeders');
  });

  it('shows only the open feeder when too many are ticked', async () => {
    const many = Array.from({ length: MAP_DETAIL_LIMIT + 1 }, (_, i) => `RVS-${String(i + 1).padStart(2, '0')}`);
    store.tree.set(many.map((code) => ({ level: 'feeder', code, name: code, children: [], mode: 'geo' }) as TreeNode));
    store.mapSelection.set(new Set(many));
    await start();
    expect(opened).toEqual([]);
    expect(text('scene-note')).toContain(`at most ${MAP_DETAIL_LIMIT}`);
    await store.focusFeeder('RVS-01', 'geo', false);
    await settle(50);
    expect(opened).toEqual([['RVS-01']]);
  });

  it('follows what the assistant shows, and jumps to far places', async () => {
    const map = await start();
    store.mapCommands.next({ kind: 'fly', lonlat: [-49.99, -20], zoom: 14 });
    store.mapCommands.next({ kind: 'fly', lonlat: [-47, -20] });
    store.mapCommands.next({ kind: 'fit', bbox: [-50, -20.001, -49.984375, -20] });
    expect(map.moves.map((m) => [m.center[0], m.zoom, m.duration])).toEqual([[-49.99, 17.5, 1500], [-47, 18, 0], [-49.9921875, 15, 900]]);
    const paint = vi.spyOn(SceneLayer.prototype, 'paint');
    await store.focusFeeder('RVS-01', 'geo', false);
    store.mapCommands.next({ kind: 'highlight', ids: ['overhead_line:S1'], severity: 'error' });
    await settle();
    expect([...paint.mock.lastCall![0]!.keys()]).toContain('section/RVS-01/S1');
  });

  describe('with a photographed place', () => {
    const ring: [number, number][] = [[-50.001, -20.001], [-49.999, -20.001], [-49.999, -19.999], [-50.001, -20.001]];
    let drawn: string[][];
    let met: Met | null;
    beforeEach(() => {
      const placement: Placement = { lon: -50, lat: -20, height: 0, turn: 0, scale: 1, by: 'photos', points: [] };
      photographed = [{ id: 'yard', name: 'Yard', status: 'done', credit: 'Somebody', area: [], placement, on_map: ring, bounds: [-50.001, -20.001, -49.999, -19.999] }];
      drawn = [];
      met = null;
      vi.spyOn(CaptureLayer.prototype, 'show').mockImplementation((all: readonly CaptureOnMap[]) => void drawn.push(all.map((c) => c.id)));
      vi.spyOn(CaptureLayer.prototype, 'fade').mockReturnValue();
      vi.spyOn(CaptureLayer.prototype, 'pick').mockImplementation(() => Promise.resolve(met));
    });

    it('draws it below the model, and no buildings of the map there', async () => {
      const map = await start();
      expect(map.layers.map((l) => l.id)).toEqual(['captures-3d', 'scene-RVS-01+RVS-02']);
      expect(drawn.at(-1)).toEqual(['yard']);
      expect(JSON.stringify(map.filters['buildings'])).toContain('MultiPolygon');
      expect(map.data['network'].features.filter((f) => f.properties['kind'] === 'capture').length).toBe(1);
      TestBed.inject(Captures).toggle('yard');
      await settle();
      expect(drawn.at(-1)).toEqual([]);
      expect(JSON.stringify(map.filters['buildings'])).not.toContain('MultiPolygon');
    });

    it('needs no graphics memory for photographs when there are none', async () => {
      photographed = [];
      expect((await start()).layers.map((l) => l.id)).toEqual(['scene-RVS-01+RVS-02']);
      expect(drawn).toEqual([]);
    });

    it('places it: first in the photographs, then in the model or on the map', async () => {
      const map = await start();
      const captures = TestBed.inject(Captures);
      await captures.place(captures.all()[0], [-50, -20]);
      await settle();
      expect(map.visible['scene-RVS-01+RVS-02']).toBe('none'); // it would stand before the photographs
      await click(map, null); // where they show nothing
      expect(captures.placing()!.seen).toBeNull();
      met = { capture: 'yard', at: [1, 2, 3], place: [-50.0001, -20, 0] };
      await click(map, null);
      expect(captures.placing()!.seen).toEqual(met);
      expect(map.visible['scene-RVS-01+RVS-02']).toBe('visible');
      expect(map.data['network'].features.map((f) => f.properties['label']).filter(Boolean)).toEqual(['1?']);
      await click(map, { kind: 'structure', id: 'P1', feeder: 'RVS-01' });
      const [{ points }] = placed.at(-1) as [{ points: Match[] }];
      expect(points).toEqual([{ at: [1, 2, 3], lon: -50, lat: -20, name: expect.stringContaining('P1') as string }]);
      expect(store.selected()).toBeNull(); // the click selects nothing
      const before = map.grounds.length;
      await captures.save();
      await settle();
      expect(placed.at(-1)).toEqual([{ points }, true]);
      expect(map.grounds.length).toBeGreaterThan(before); // it stands on another ground now
    });
  });
});
