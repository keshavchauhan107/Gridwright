import {
  AfterViewInit, ChangeDetectionStrategy, Component, ElementRef as Host, Injectable, NgZone, OnDestroy, computed, effect, inject, input,
  output, signal, untracked, viewChild,
} from '@angular/core';
import type { GeoJSONSource, Map as MapLibreMap, MapMouseEvent } from 'maplibre-gl';

import { MAP_DETAIL_LIMIT, MapCommand, MapViewport, WorkspaceStore, findingRefs } from '../../core/workspace.store';
import { loadMapSettings } from '../map/map-settings';
import { boundsOf, deviceOf, elementOf, featuresOf, linear, nearestOn, refOf, studyColours } from './elements';
import { ElementRef } from './engine/glb';
import { SceneLayer, keyOf } from './engine/scene-layer';
import { Clearance, SceneApi, SceneInfo } from './scene-api';
import {
  ABOVE, GROUNDS, Ground, MAX_PITCH, ON, cableFilter, compareLess, followGround, groundFor, groundLines, sceneStyle, shown,
} from './scene-map';
import { ScenePanel, ScenePanelComponent } from './scene-panel.component';

/** Where the camera is, for the controls and the status bar of the map view. */
export interface CameraMove {
  zoom: number;
  bearing: number;
  cursor?: [number, number];
}

interface Place {
  center: [number, number];
  zoom: number;
}

/** What is shown, also when the view is opened again. */
@Injectable({ providedIn: 'root' })
export class SceneSettings {
  readonly buildings = signal(true);
  readonly lowVoltage = signal(true);
  readonly phases = signal(true);
  /** The last scene of the feeders that were shown together. */
  readonly last = new Map<string, string>();
}

const SEVERITY = { error: '#e03131', warning: '#f08c00', info: '#1c7ed6' };
const UPDATING = { text: 'Updating the 3D view with the latest changes…', busy: true };
/** Below this zoom the middle of the 2D map says nothing about a place in the network. */
const TOWN_ZOOM = 9;
/** From this zoom on single poles can be told apart; a view opens a little closer. */
const STREET_ZOOM = 16.5;
const OPEN_ZOOM = 17.5;
const OPEN_PITCH = 65;
/** A span is looked at from the side, almost level, and this many pixels long. */
const SIDE_PITCH = 76;
const SPAN_LENGTH = 420;
/** Places farther away (metres) are shown at once instead of by a flight. */
const FLIGHT = 10_000;
/** Pixels on the right that an open panel covers. */
const PANEL = 352;
/** Of the ground per tile, in both directions; MapLibre's 128 are finer than the elevation model close by. */
const MESH = 64;

const middle = ([w, s, e, n]: readonly number[]): [number, number] => [(w + e) / 2, (s + n) / 2];

/**
 * The ticked feeders as they stand in the street. A map of its own on the same place as the 2D map, which it hands
 * its camera back to; what is selected, and which feeders are shown, is the same everywhere in the app.
 */
@Component({
  selector: 'app-scene-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [ScenePanelComponent],
  template: `
    <div #mapEl class="map" [class.hit]="!!hovered()" data-testid="scene-map"></div>
    @if (note(); as n) {
      <div class="note" [class.problem]="n.problem" [attr.role]="n.problem ? 'alert' : 'status'" data-testid="scene-note">
        @if (n.busy) { <span class="spinner"></span> }
        <span>{{ n.text }}</span>
        @if (n.problem) { <button type="button" (click)="again()">Try again</button> }
      </div>
    }
    <app-scene-panel [scene]="scene()" [element]="selected()" [open]="panel()" [study]="study()" [(ground)]="ground"
      [(buildings)]="settings.buildings" [(lowVoltage)]="settings.lowVoltage" [(phases)]="settings.phases" [grounds]="grounds"
      [feeder]="store.activeFeeder()" [feeders]="feeders().length" (show)="show($event)" (clearance)="measure($event)" (dismiss)="choose(null)"
      (closed)="panelClosed.emit()" />
  `,
  styles: `
    :host { position: absolute; inset: 0 0 26px 0; display: block; background: #dfe6ea; }
    .map { position: absolute; inset: 0; }
    .map.hit ::ng-deep canvas { cursor: pointer; }
    /* the sources of the ground in one or two lines at the bottom, clear of the view bar on the right */
    .map ::ng-deep .maplibregl-ctrl-bottom-left { bottom: 0; max-width: calc(100% - 330px); }
    .map ::ng-deep .maplibregl-ctrl-attrib { margin: 0 0 6px 8px; line-height: 1.35; }
    .note { position: absolute; left: 50%; bottom: 84px; transform: translateX(-50%); z-index: 3; display: flex; align-items: center; gap: 8px;
      width: max-content; max-width: 70%; padding: 9px 14px; background: #fff; border: 1px solid #e3e6ea; border-radius: 8px; font-size: 13px;
      color: #1f2a37; box-shadow: 0 4px 16px rgba(15, 23, 42, .12); }
    .note.problem { border-color: #ffc9c9; }
    .note button { border: 0; background: none; color: var(--brand); font: inherit; font-weight: 600; cursor: pointer; padding: 0; white-space: nowrap; }
    .spinner { flex: none; width: 14px; height: 14px; border-radius: 50%; border: 2px solid #d7e9df; border-top-color: var(--brand);
      animation: scene-spin .8s linear infinite; }
    @keyframes scene-spin { to { transform: rotate(360deg); } }
    @media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
  `,
})
export class SceneViewComponent implements AfterViewInit, OnDestroy {
  protected readonly store = inject(WorkspaceStore);
  private readonly api = inject(SceneApi);
  private readonly zone = inject(NgZone);
  private readonly mapEl = viewChild.required<Host<HTMLDivElement>>('mapEl');

  readonly panel = input<ScenePanel>(null);
  /** Where to open, when the app was asked to go somewhere before this view was there. */
  readonly at = input<[number, number] | null>(null);
  /** Where the 2D map looks. */
  readonly from = input<() => MapViewport | null>(() => null);
  readonly panelClosed = output<void>();
  readonly moved = output<CameraMove>();

  map: MapLibreMap | null = null;
  private lib: typeof import('maplibre-gl') | null = null;
  private layer: SceneLayer | null = null;
  private leaving: SceneLayer[] = []; // shown until the present one has loaded
  private readonly gone = new AbortController();
  private opening: AbortController | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private picking = false; // one question to the graphics card at a time
  private pointer: { x: number; y: number } | null = null;
  private flight: { zoom: number; pitch: number } | null = null; // how the camera should stand where it is going
  private placed = false; // the camera is where the network is
  private told: CameraMove = { zoom: NaN, bearing: NaN };
  private readonly commands = this.store.mapCommands.subscribe((c) => this.run(c));

  protected readonly grounds = GROUNDS;
  protected readonly ground = signal<Ground>(groundFor(loadMapSettings().basemap));
  protected readonly settings = inject(SceneSettings);
  protected readonly study = computed(() => !!this.store.studyOverlay());
  protected readonly scene = signal<SceneInfo | null>(null);
  protected readonly note = signal<{ text: string; busy?: boolean; problem?: boolean } | null>({ text: 'Opening the 3D view…', busy: true });
  protected readonly hovered = signal<ElementRef | null>(null);
  /** The clicked element when it is none of the app's devices: a pole or a low-voltage line. */
  private readonly picked = signal<ElementRef | null>(null);
  /** The finding of the clearance check that is looked at. */
  private readonly clearance = signal<Clearance | null>(null);
  private readonly ready = signal(false);
  private readonly marked = signal<{ refs: string[]; severity: keyof typeof SEVERITY }>({ refs: [], severity: 'info' });

  /** The feeders to show: the ticked ones and the open one; only the open one when too many are ticked. */
  protected readonly feeders = computed(() => {
    const active = this.store.activeFeeder();
    const all = new Set([...this.store.mapSelection(), ...(active ? [active] : [])].filter((c) => this.store.canShow(c, 'geo')));
    return all.size <= MAP_DETAIL_LIMIT ? [...all].sort() : active ? [active] : [];
  }, { equal: (a, b) => a.join() === b.join() });
  /** The selection of the app as an element of the scene. */
  protected readonly selected = computed<ElementRef | null>(() => {
    const [device, feeder] = [this.store.selected(), this.store.activeFeeder()];
    return device && feeder ? elementOf(device, feeder, this.store.activeGeojson()) : this.picked();
  }, { equal: (a, b) => a === b || (!!a && !!b && keyOf(a) === keyOf(b)) });

  constructor() {
    effect(() => {
      this.feeders();
      this.store.networkVersion(); // edits by hand, and undo
      this.store.sldVersion(); // edits by the assistant
      if (this.ready()) untracked(() => this.later());
    });
    effect(() => {
      if (!this.ready()) return;
      const { store } = this;
      const lines = groundLines({ feeders: this.feeders(), overview: store.overview(), grid: store.gridOverview(),
        details: [store.activeGeojson(), store.mapDetails()], route: store.route(), study: store.studyOverlay(),
        clearance: this.clearance() });
      (this.map!.getSource('network') as GeoJSONSource).setData(lines as never);
    });
    effect(() => this.ready() && this.map!.setFilter('cable-selected', cableFilter(this.selected())));
    effect(() => {
      if (!this.ready()) return;
      for (const [id, grounds] of Object.entries(ON)) {
        if (this.map!.getLayer(id)) this.map!.setLayoutProperty(id, 'visibility', shown(grounds.includes(this.ground())).visibility);
      }
    });
    effect(() => { if (this.ready() && this.store.overview()) untracked(() => this.arrive()); });
    effect(() => this.ready() && this.map!.setLayoutProperty('buildings', 'visibility', shown(this.settings.buildings()).visibility));
    // the scene; `scene` is read so that a new one gets it all
    effect(() => { this.scene(); this.layer?.select(this.selected()); });
    effect(() => { this.scene(); this.layer?.showLowVoltage(this.settings.lowVoltage()); });
    // a red wire is either phase B or a low voltage: while a study is shown, only its values have colours
    effect(() => { this.scene(); this.layer?.colourByPhase(this.settings.phases() && !this.study()); });
    effect(() => {
      this.scene();
      const colours = studyColours(this.store.studyOverlay());
      const { refs, severity } = this.marked();
      const feeder = this.store.activeFeeder() ?? '';
      for (const ref of refs) {
        const section = ref.startsWith('section:');
        colours.set(keyOf({ kind: section ? 'section' : 'device', id: section ? ref.slice(8) : ref, feeder }), linear(SEVERITY[severity]));
      }
      this.layer?.paint(colours.size ? colours : null);
    });
    effect(() => { if (this.panel() !== 'clearances') this.clearance.set(null); });
    // a device selected elsewhere (hierarchy, assistant) takes the place of a pole that was clicked here
    effect(() => { if (this.store.selected()) this.picked.set(null); });
  }

  async ngAfterViewInit(): Promise<void> {
    try {
      const [module, terrain] = await Promise.all([import('maplibre-gl'), this.api.terrain(this.gone.signal)]);
      if (this.gone.signal.aborted) return;
      const lib = (this.lib = ((module as { default?: unknown }).default ?? module) as typeof import('maplibre-gl')); // CommonJS bundle
      const place = untracked(() => this.start());
      const { center, zoom } = place ?? this.from()() ?? { center: [0, 0] as [number, number], zoom: 2 };
      this.placed = !!place;
      this.zone.runOutsideAngular(() => {
        const map = (this.map = new lib.Map({
          container: this.mapEl().nativeElement,
          style: sceneStyle(untracked(this.ground), terrain),
          center,
          zoom,
          pitch: place ? OPEN_PITCH : 0,
          maxPitch: MAX_PITCH,
          maxZoom: 23,
          attributionControl: false,
          canvasContextAttributes: { antialias: true },
        }));
        map.addControl(new lib.AttributionControl({ compact: true }), 'bottom-left');
        // for browser tests
        Object.defineProperties(this.mapEl().nativeElement, { maplibre: { value: map }, sceneLayer: { get: () => this.layer } });
        map.on('terrain', () => {
          if (map.terrain) map.terrain.meshSize = MESH;
          compareLess(map);
        });
        followGround(map);
        map.on('movestart', (e) => { if (e.originalEvent) this.flight = null; });
        map.on('idle', () => this.arrived());
        // not `load`, which waits for the pictures of the whole ground
        map.on('style.load', () => {
          // coarser ground towards the horizon: otherwise MapLibre paints all of it again in every frame (docs/adr/0019).
          // It applies to the sources that there are
          map.setSourceTileLodParams(14, 3);
          this.zone.run(() => this.ready.set(true));
        });
        map.on('move', () => this.tell());
        map.on('moveend', () => this.zone.run(() => this.store.mapMoves.update((v) => v + 1)));
        map.on('mousemove', (e) => this.follow(e));
        map.on('mouseout', () => this.zone.run(() => this.point(null)));
        map.on('click', (e) => void this.zone.run(() => this.click(e)));
        map.getCanvas().addEventListener('webglcontextlost', () => this.zone.run(() =>
          this.note.set({ text: 'The graphics card stopped the 3D view. Switch to Map and back to open it again.' })));
      });
      this.tell();
    } catch (error) {
      this.fail(error);
    }
  }

  ngOnDestroy(): void {
    this.gone.abort();
    this.opening?.abort();
    clearTimeout(this.timer);
    this.commands.unsubscribe();
    if (!this.map) return;
    const [center, zoom] = [this.map.getCenter().toArray(), this.map.getZoom()];
    this.map.remove();
    this.map = null;
    if (this.placed) this.store.mapCommands.next({ kind: 'look', center, zoom }); // the 2D map goes on from here
  }

  // ------------------------------------------------------------------ the scene
  private later(): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => void this.refresh(), this.layer ? 600 : 0); // ticks and edits often come in series
  }

  /** Opens the scene of the shown feeders. The present one stays until the new one is there. */
  private async refresh(): Promise<void> {
    this.opening?.abort();
    const { signal } = (this.opening = new AbortController());
    const feeders = this.feeders();
    if (!feeders.length) {
      this.replace(null);
      this.note.set({ text: this.store.mapSelection().size > MAP_DETAIL_LIMIT
        ? `Open a feeder, or tick at most ${MAP_DETAIL_LIMIT}: more do not fit into the 3D view`
        : 'Tick feeders in the Network hierarchy to see them in 3D' });
      return;
    }
    const what = feeders.length === 1 ? 'the feeder' : `${feeders.length} feeders`;
    this.note.set(this.layer ? UPDATING : { text: `Opening ${what} in 3D…`, busy: true });
    const last = this.settings.last.get(feeders.join());
    if (last && !this.layer) void this.meanwhile(last, signal); // after an edit, the answer to the order takes seconds
    try {
      const scene = await this.api.open(feeders, signal, (previous) => {
        this.note.set(this.layer ? UPDATING
          : { text: `Building ${what} in 3D. This is only needed once${feeders.length > 4 ? ' and can take a minute' : ''}…`, busy: true });
        if (previous && !this.layer) void this.meanwhile(previous, signal);
      });
      if (signal.aborted) return;
      this.settings.last.set(feeders.join(), scene.id);
      this.replace(scene);
      this.note.set(null);
      this.arrive();
    } catch (error) {
      if (!signal.aborted) this.fail(error);
    }
  }

  /** The last scene of the same feeders, until the present one is there: mostly little has changed since. */
  private async meanwhile(id: string, signal: AbortSignal): Promise<void> {
    const scene = await this.api.scene(id, signal).catch(() => null); // deleted since: then without it
    if (scene?.status !== 'done' || signal.aborted || this.layer) return;
    this.replace(scene);
    this.note.set(UPDATING);
    this.arrive();
  }

  /** After a problem: everything from the start. */
  protected again(): void {
    if (!this.map) {
      this.note.set({ text: 'Opening the 3D view…', busy: true });
      void this.ngAfterViewInit();
      return;
    }
    this.replace(null);
    void this.refresh();
  }

  private replace(scene: SceneInfo | null): void {
    if (scene && scene.id === this.scene()?.id) return;
    if (this.layer) this.leaving.push(this.layer);
    this.layer = scene && new SceneLayer({
      id: `scene-${scene.id}`,
      load: (name, signal) => this.api.file(scene.id, name, signal),
      onReady: () => setTimeout(() => this.clear()), // not while the map draws
      onError: (error) => this.zone.run(() => this.fail(error)),
    });
    if (!this.layer) this.clear();
    else {
      const same = this.leaving.findIndex((l) => l.id === this.layer!.id); // an edit that was undone at once
      if (same >= 0) this.map!.removeLayer(this.leaving.splice(same, 1)[0].id);
      this.map!.addLayer(this.layer, ABOVE);
    }
    this.scene.set(scene);
  }

  private clear(): void {
    for (const layer of this.leaving.splice(0)) this.map?.removeLayer(layer.id);
  }

  private fail(error: unknown): void {
    if (this.gone.signal.aborted) return;
    this.note.set({ text: error instanceof Error ? error.message : 'The 3D view could not be loaded', problem: true });
  }

  // ------------------------------------------------------------------ camera
  /** Where to look first: where the app was asked to go, else at the selected device, else at the street on the 2D map,
   *  else at the line nearest to its middle, or to the middle of the feeders. Null: it is not known yet where they are. */
  private start(): Place | null {
    const asked = this.at();
    if (asked) return { center: asked, zoom: 18 };
    const [lines, active, selected] = [this.store.overview(), this.store.activeFeeder(), this.selected()];
    const at = selected && boundsOf(featuresOf([refOf(selected)], this.store.activeGeojson()));
    if (at) return { center: middle(at), zoom: 18.5 };
    const shown = new Set(this.feeders());
    const all = boundsOf((lines?.features ?? []).filter((f) => shown.has(String(f.properties['feeder']))));
    if (!all) return null;
    const flat = this.from()();
    const from = flat && flat.zoom >= TOWN_ZOOM ? flat : null;
    const near = nearestOn(lines, shown, from?.center ?? middle(all))!;
    if (from && from.zoom >= STREET_ZOOM) {
      const [w, s, e, n] = from.bbox;
      const inView = near[0] >= w && near[0] <= e && near[1] >= s && near[1] <= n;
      if (inView) return { center: from.center, zoom: Math.max(from.zoom, OPEN_ZOOM) };
    }
    return { center: (active && nearestOn(lines, new Set([active]), from?.center ?? near)) || near, zoom: OPEN_ZOOM };
  }

  /** The view was opened before the app knew where the network is. */
  private arrive(): void {
    const place = this.placed ? null : this.start();
    if (place) this.go({ ...place, pitch: OPEN_PITCH }, 0);
  }

  private go(to: Place & { pitch?: number; bearing?: number }, duration = 900): void {
    this.placed = true;
    this.flight = { zoom: to.zoom, pitch: to.pitch ?? this.map!.getPitch() };
    // how high the ground of a far place is, is not known yet: a flight there would go through it
    const far = this.map!.getCenter().distanceTo(this.lib!.LngLat.convert(to.center)) > FLIGHT;
    const beside = this.panel() || this.selected() ? Math.min(PANEL, this.map!.getContainer().clientWidth / 2) : 0;
    this.map!.easeTo({ ...to, duration: far ? 0 : duration, offset: [-beside / 2, 0] });
  }

  /** While the ground of a new place is loading, MapLibre may take the camera to be inside it, and lift and tilt it. */
  private arrived(): void {
    const { flight } = this;
    this.flight = null;
    if (flight && Math.abs(this.map!.getPitch() - flight.pitch) > 0.5) this.map!.easeTo({ ...flight, duration: 300 });
  }

  /** For the controls and the status bar, and only what changes something there: they would slow a flight down. */
  private tell(cursor?: [number, number]): void {
    if (!this.map) return;
    const [zoom, bearing] = [Math.round(this.map.getZoom() * 10) / 10, Math.round(this.map.getBearing())];
    if (!cursor && zoom === this.told.zoom && bearing === this.told.bearing) return;
    this.told = { zoom, bearing, cursor };
    this.zone.run(() => this.moved.emit(this.told));
  }

  private run(c: MapCommand): void {
    const { map } = this;
    if (!map) return;
    if (c.kind === 'fit') {
      const [w, s, e, n] = c.bbox;
      const camera = map.cameraForBounds([[w, s], [e, n]], { padding: 80, maxZoom: 19.5 });
      if (camera?.center && camera.zoom !== undefined) this.go({ center: this.lib!.LngLat.convert(camera.center).toArray(), zoom: camera.zoom });
    } else if (c.kind === 'fly') {
      this.go({ center: c.lonlat, zoom: Math.max(c.zoom ?? 18, OPEN_ZOOM) }, 1500);
    } else if (c.kind === 'zoom') {
      map.easeTo({ zoom: c.level ?? map.getZoom() + (c.step ?? 0) });
    } else if (c.kind === 'clear_selection') {
      this.picked.set(null);
      this.marked.set({ refs: [], severity: 'info' });
    } else if (c.kind === 'highlight') {
      const refs = findingRefs(c.ids);
      this.marked.set({ refs, severity: c.severity ?? 'warning' });
      const bbox = boundsOf(featuresOf(refs, this.store.activeGeojson()));
      if (bbox) this.run({ kind: 'fit', bbox });
      else if (refs.length) this.store.notify('Not drawn in 3D (only in the network data)', 'info');
    }
  }

  /** Goes to an element of a list and selects it. */
  protected show(e: ElementRef & { lonlat: [number, number] }): void {
    if (this.map) this.go({ center: e.lonlat, zoom: Math.max(this.map.getZoom(), 19), pitch: OPEN_PITCH });
    void this.choose(e);
  }

  /** Goes to a finding of the clearance check: beside its span, where one sees how the conductors hang. */
  protected measure(f: Clearance | null): void {
    this.clearance.set(f);
    if (!f || !this.map) return;
    const metresPerPixel = f.span_m / SPAN_LENGTH;
    const zoom = Math.log2((78_271.5 * Math.cos((f.lonlat[1] * Math.PI) / 180)) / metresPerPixel);
    const sides = [f.direction_deg + 90, f.direction_deg - 90];
    const turn = (to: number) => Math.abs(((to - this.map!.getBearing() + 540) % 360) - 180);
    const bearing = turn(sides[0]) <= turn(sides[1]) ? sides[0] : sides[1]; // the one that is closer to where it looks now
    this.go({ center: f.lonlat, zoom: Math.min(20.5, Math.max(17, zoom)), pitch: SIDE_PITCH, bearing });
    void this.choose(f.element);
  }

  // ------------------------------------------------------------------ pointer
  private follow(e: MapMouseEvent): void {
    this.pointer = e.point;
    this.tell([e.lngLat.lng, e.lngLat.lat]);
    void this.look();
  }

  private async look(): Promise<void> {
    if (this.picking || !this.layer || this.map!.isMoving()) return;
    this.picking = true;
    try {
      while (this.pointer && this.layer) {
        const { x, y } = this.pointer;
        this.pointer = null;
        const found = await this.elementAt(x, y);
        this.zone.run(() => this.point(found));
      }
    } finally {
      this.picking = false;
    }
  }

  private point(e: ElementRef | null): void {
    this.hovered.set(e);
    this.layer?.hover(e);
  }

  /** The element at a pixel: of the scene, else a buried cable on the ground. */
  private async elementAt(x: number, y: number): Promise<ElementRef | null> {
    const found = await this.layer?.pick(x, y);
    if (found || !this.map) return found ?? null;
    const { map } = this;
    const near = (d: number) => map.queryRenderedFeatures([[x - d, y - d], [x + d, y + d]], { layers: ['cables'] })[0];
    const cable = near(1) ?? near(5);
    return cable ? { kind: 'section', id: String(cable.properties['id']), feeder: String(cable.properties['feeder']) } : null;
  }

  private async click(e: MapMouseEvent): Promise<void> {
    await this.choose(await this.elementAt(e.point.x, e.point.y));
  }

  /** The element becomes the selection of the whole app, so its properties open as on the map. */
  protected async choose(e: ElementRef | null): Promise<void> {
    let device = null;
    if (e?.kind === 'device' || e?.kind === 'section') {
      if (e.feeder !== this.store.activeFeeder()) await this.store.focusFeeder(e.feeder, 'geo', false);
      device = deviceOf(e, this.store.activeGeojson());
    }
    this.store.selected.set(device);
    this.picked.set(e && !device ? { kind: e.kind, id: e.id, feeder: e.feeder } : null);
  }
}
