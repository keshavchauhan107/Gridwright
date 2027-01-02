import { MAX_SLOT, leaderImage, spreadStacked, stackIconOffset, stackTextOffset } from './map-stacking';
import {
  AfterViewInit,
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  NgZone,
  OnDestroy,
  computed,
  effect,
  inject,
  signal,
  untracked,
  viewChild,
} from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { firstValueFrom } from 'rxjs';
import type { GeoJSONSource, Map as MlMap, MapGeoJSONFeature, MapMouseEvent, Popup } from 'maplibre-gl';

import { ApiService } from '../../core/api.service';
import { FeatureCollection, Place } from '../../core/models';
import { DEVICE_ICONS, SYMBOLS, ToolDef } from '../../core/symbols';
import { MapCommand, MapViewport, WorkspaceStore, findingRefs, flatten } from '../../core/workspace.store';
import { FindingsPanelComponent } from './findings-panel.component';
import { mapPicture } from './map-picture';
import { MapToolbarComponent } from './map-toolbar.component';
import { MapViewToolbarComponent } from './map-view-toolbar.component';
import { DEFAULT_MAP_SETTINGS, MapSettings, SYMBOL_SCALES, loadMapSettings, saveMapSettings } from './map-settings';
import { BASEMAPS, FONT, HV_COLOR, MARKER_COLORS, MARKER_TEXT, PHASE_COLORS } from './map-styles';
import { SldViewComponent } from '../sld/sld-view.component';
import { SceneViewComponent } from '../scene3d/scene-view.component';
import type { CameraMove, SceneViewComponent as SceneView } from '../scene3d/scene-view.component';

type Panel = 'none' | 'settings' | 'assumed' | 'clearances' | 'captures';
const EMPTY: FeatureCollection = { type: 'FeatureCollection', features: [], bbox: null, properties: {} };
/** Opening view before any network data is loaded; the map then frames the data (no built-in location). */
const WORLD_VIEW = { center: [0, 20] as [number, number], zoom: 1.5 };
function viewportOf(map: MlMap): MapViewport {
  const [c, b] = [map.getCenter(), map.getBounds()];
  return { center: [c.lng, c.lat], zoom: map.getZoom(), bbox: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()] };
}

/** Bounding box of point and line features, or null when there are none. */
function featureBbox(features: FeatureCollection['features']): [number, number, number, number] | null {
  const coords = features.flatMap((f) =>
    f.geometry.type === 'Point' ? [f.geometry.coordinates as number[]] : (f.geometry.coordinates as number[][]),
  );
  if (!coords.length) return null;
  const xs = coords.map((c) => c[0]);
  const ys = coords.map((c) => c[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

/** Map zoom limits: lines show at every zoom; device symbols from street level; nodes (terminals, junctions) only
 *  when zoomed right in. MAX_ZOOM is the highest MapLibre allows (24); basemap tiles are over-zoomed past their own
 *  max. */
const MAX_ZOOM = 24;
const DEVICE_MIN_ZOOM = 18;
const NODE_MIN_ZOOM = 22;
/** `icon-size` of the device layers (zoom stops as in map-stacking's ICON_SIZE_STOPS), times the Symbol size setting. */
function deviceIconSize(scale: number): any {
  return ['interpolate', ['linear'], ['zoom'], DEVICE_MIN_ZOOM, 0.7 * scale, 21, 1 * scale, MAX_ZOOM, 1.4 * scale];
}
/** Devices at one spot (e.g. a transformer and its load) are drawn side by side: offsets from `spreadStacked`. */
const STACK_ICON_OFFSET = stackIconOffset() as [number, number];
const STACK_TEXT_OFFSET = stackTextOffset() as [number, number];

@Component({
  selector: 'app-map-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DecimalPipe, FindingsPanelComponent, MapToolbarComponent, MapViewToolbarComponent, SldViewComponent, SceneViewComponent],
  template: `
    <div #mapEl class="map" [class.picking]="!!store.activeTool()" [class.behind]="store.view() === 'schematic' || threeD()"></div>
    @if (threeD()) {
      <!-- the same feeders and selection in 3D, on a map of its own (docs/adr/0019); a lazy chunk like the diagram editor -->
      @defer (on immediate) {
        <app-scene-view #scene [panel]="scenePanel()" [at]="early()" [from]="flat" (panelClosed)="panel.set('none')" (moved)="followed($event)" />
      } @loading (minimum 200ms) {
        <div class="map-note" role="status"><span class="spinner"></span>Loading the 3D view...</div>
      } @error {
        <div class="map-note" role="alert">The 3D view could not be loaded. Reload the page.</div>
      }
    }
    @if (store.view() === 'schematic') {
      <!-- the single-line diagram: its own document and coordinate system (SLD-GRID), drawn over the map area.
           Deferred: the editor (ngx-sldeditor) is a lazy chunk, loaded the first time the view opens. -->
      @defer (on immediate) {
        <app-sld-view />
      } @loading (minimum 200ms) {
        <div class="map-note" role="status"><span class="spinner"></span>Loading the diagram editor...</div>
      } @error {
        <div class="map-note" role="alert">The diagram editor could not be loaded. Reload the page.</div>
      }
    }

    <!-- top-left: search + view toggle -->
    <div class="top-left">
      <button class="square" type="button" title="Search places, substations, feeders" (click)="searchOpen.set(!searchOpen())">
        <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></svg>
      </button>
      @if (searchOpen()) {
        <div class="search-box">
          <input #searchInput type="search" placeholder="Search a place, substation or feeder" (keydown.enter)="search(searchInput.value)" autofocus />
          @for (p of results(); track p.name + p.lonlat[0]) {
            <button type="button" class="result" (click)="pick(p)">
              <strong>{{ p.name }}</strong><small>{{ p.kind }} · {{ p.source }}</small>
            </button>
          }
        </div>
      }
      <div class="segmented" role="group" aria-label="View">
        <button type="button" [class.on]="store.view() === 'geo' && !threeD()" (click)="store.setView('geo')">Map</button>
        @if (store.meta()?.scenes) {
          <button type="button" [class.on]="threeD()" title="The network as it stands in the street" data-testid="view-3d"
            (click)="store.setView('geo', null, true)">3D</button>
        }
        <button type="button" [class.on]="store.view() === 'schematic'" (click)="showSchematic()">Schematic</button>
      </div>
      @if (threeD()) {
        <button type="button" class="beside" [class.on]="panel() === 'clearances'" [attr.aria-expanded]="panel() === 'clearances'"
          title="How far the conductors are from the ground, streets and buildings" data-testid="scene-clearances-button"
          (click)="togglePanel('clearances')">Clearances</button>
        <button type="button" class="beside" [class.on]="panel() === 'assumed'" [attr.aria-expanded]="panel() === 'assumed'"
          title="What the data does not say and was filled in" data-testid="scene-assumed-button" (click)="togglePanel('assumed')">Assumptions</button>
        <button type="button" class="beside" [class.on]="panel() === 'captures'" [attr.aria-expanded]="panel() === 'captures'"
          title="Photographed places behind the model" data-testid="scene-captures-button" (click)="togglePanel('captures')">Captures</button>
      }
    </div>


    <!-- right: tool column -->
    <div class="tools" data-tip-pos="left">
      <button type="button" title="Re-centre the network — back to the default view of the open feeder(s)" aria-label="Re-centre"
        data-testid="recenter" (click)="recenter()"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3" /><circle cx="12" cy="12" r="8" /><path d="M12 1v3M12 20v3M1 12h3M20 12h3" /></svg></button>
      <!-- map-only controls: not shown in the Schematic view -->
      @if (store.view() === 'geo') {
        <button type="button" title="Reset rotation and tilt" (click)="resetNorth()"><svg viewBox="0 0 24 24"><path d="M4 12a8 8 0 1 0 3-6.2M4 4v4h4" /></svg></button>
        <button type="button" title="Go to my location" (click)="locate()"><svg viewBox="0 0 24 24"><path d="M12 21s-6-5.5-6-11a6 6 0 0 1 12 0c0 5.5-6 11-6 11z" /><circle cx="12" cy="10" r="2" /></svg></button>
      }
      <button type="button" title="Import an SLD (hand-drawn, printed or CAD drawing, photo, scan or PDF)" [class.on]="store.sketchUploadOpen()" (click)="store.sketchUploadOpen.set(true)"><svg viewBox="0 0 24 24"><path d="M4 20h4l10-10-4-4L4 16z" /><path d="M13.5 6.5l4 4" /><path d="M3 4h7M3 8h4" /></svg></button>
      @if (store.view() === 'geo') {
        <button type="button" title="Map settings" [class.on]="panel() === 'settings'" (click)="togglePanel('settings')"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3" /><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" /></svg></button>
      }
      <button type="button" title="Validate active feeder" aria-label="Validate" [disabled]="!store.activeFeeder()" (click)="store.validateActive()"><svg viewBox="0 0 24 24"><path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z" /><path d="M8.5 12l2.5 2.5 4.5-5" /></svg></button>
    </div>

    @if (panel() === 'settings' && store.view() === 'geo' && !threeD()) {
      <div class="panel settings">
        <h3>Map settings</h3>
        <label>Basemap
          <select [value]="settings().basemap" (change)="setBasemap($any($event.target).value)">
            @for (b of basemaps; track b.id) { <option [value]="b.id" [selected]="b.id === settings().basemap">{{ b.label }}</option> }
          </select>
        </label>
        <label>Basemap brightness <small>{{ settings().basemapOpacity * 100 | number: '1.0-0' }} %{{ !rasterBasemap() ? ' (raster maps only)' : settings().basemapOpacity === 0 ? ' · hidden' : '' }}</small>
          <input type="range" min="0" max="1" step="0.05" [value]="settings().basemapOpacity" [disabled]="!rasterBasemap()"
            (input)="update({ basemapOpacity: +$any($event.target).value })" />
        </label>
        <label>Symbol size
          <select [value]="settings().symbolScale" (change)="update({ symbolScale: +$any($event.target).value })">
            @for (o of symbolScales; track o.value) { <option [value]="o.value" [selected]="o.value === settings().symbolScale">{{ o.label }}</option> }
          </select>
        </label>
        <h4>Show</h4>
        <label class="check"><input type="checkbox" [checked]="settings().labels" (change)="update({ labels: !settings().labels })" /> Device labels (zoom 18+)</label>
        <label class="check"><input type="checkbox" [checked]="settings().nodes" (change)="update({ nodes: !settings().nodes })" /> Nodes and junctions (zoom 22+)</label>
        <label class="check"><input type="checkbox" [checked]="settings().overview" (change)="update({ overview: !settings().overview })" /> Lines of ticked feeders</label>
        <label class="check"><input type="checkbox" [checked]="settings().hvLines" (change)="update({ hvLines: !settings().hvLines })" /> High-voltage lines</label>
        <label class="check"><input type="checkbox" [checked]="settings().scaleBar" (change)="update({ scaleBar: !settings().scaleBar })" /> Scale bar</label>
        <label class="check"><input type="checkbox" [checked]="settings().rotate" (change)="update({ rotate: !settings().rotate })" /> Rotate and tilt the map</label>
        <button type="button" class="ghost" (click)="resetSettings()">Reset settings</button>
      </div>
    }

    <app-findings-panel />
    @if (store.studyOverlay(); as ov) {
      <div class="study-legend" data-testid="study-legend" [attr.data-overlay]="ov.name"
        [class.with-findings]="store.findings().length > 0">
        <div class="sl-head">
          <strong>{{ ov.legend.title ?? ov.name }}</strong>
          <span class="sl-unit">{{ ov.legend.unit }}</span>
          @if (ov.level !== undefined && ov.level !== null && ov.level !== 1) { <span class="sl-unit">at {{ ov.level * 100 | number: '1.0-0' }} % load</span> }
          <button type="button" class="sl-close" title="Remove the study colours" aria-label="Remove the study colours"
            data-testid="study-legend-close" (click)="store.clearStudyOverlay()">&times;</button>
        </div>
        <div class="sl-bar" [style.background]="legendGradient()"></div>
        <div class="sl-ticks">@for (s of ov.legend.stops; track $index) { <span>{{ s[0] }}</span> }</div>
        @if (store.studyOverlayNames().length > 1) {
          <div class="sl-chips" role="group" aria-label="Overlay">
            @for (n of store.studyOverlayNames(); track n) {
              <button type="button" [class.on]="n === ov.name" [attr.data-testid]="'overlay-chip-' + n"
                (click)="switchOverlay(n)">{{ overlayLabel(n) }}</button>
            }
          </div>
        }
        @if (store.studyTable(); as t) {
          <details class="sl-table" open data-testid="study-table">
            <summary>{{ t.title }} <span class="sl-unit">({{ t.rows.length }})</span></summary>
            <div class="sl-scroll">
              <table>
                <thead><tr>@for (c of t.columns.slice(0, 4); track $index) { <th>{{ c }}</th> }</tr></thead>
                <tbody>
                  @for (r of t.rows.slice(0, 25); track $index) {
                    <tr [class.go]="!!r.lonlat" [attr.title]="r.lonlat ? 'Show on the map' : null" (click)="store.showStudyRow(r)"
                      [attr.data-testid]="'study-row-' + $index">
                      @for (c of r.cells.slice(0, 4); track $index) { <td>{{ c }}</td> }
                    </tr>
                  }
                </tbody>
              </table>
            </div>
          </details>
        }
        @if (store.studyLevels().length > 1) {
          <div class="sl-chips" role="group" aria-label="Load level">
            @for (l of store.studyLevels(); track l) {
              <button type="button" [class.on]="l === (ov.level ?? 1)" [attr.data-testid]="'level-chip-' + l"
                (click)="switchLevel(l)">{{ l === 1 ? 'Peak' : (l * 100 | number: '1.0-0') + ' %' }}</button>
            }
          </div>
        }
      </div>
    }
    @if (store.view() === 'geo') {
      <!-- built from the SLD editor's toolbar parts: deferred so the editor library stays out of the initial bundle -->
      @defer (on idle) {
        <div class="map-controls">
          @if (!threeD()) { <app-map-toolbar /> }
          <app-map-view-toolbar [zoom]="zoom()" [labels]="threeD() ? null : labels()" [feeder]="store.activeFeeder()"
            (zoomIn)="shownMap()?.zoomIn()" (zoomOut)="shownMap()?.zoomOut()" (fit)="fitFeeder()" (toggleLabels)="update({ labels: !labels() })"
            (validate)="store.validateActive()" />
        </div>
      } @error {
        <div class="map-note" role="alert" style="top: auto; bottom: 24px">The map tools could not be loaded. Reload the page.</div>
      }
    }


    <!-- bottom-right: compass -->
    @if (store.view() === 'geo') {
    <button class="compass" type="button" title="Reset north" (click)="resetNorth()" [style.transform]="'rotate(' + -bearing() + 'deg)'">
      <svg viewBox="0 0 40 40"><path d="M20 4l6 16h-12z" fill="#2b2f36" /><path d="M20 36l-6-16h12z" fill="#b8bec7" /></svg>
    </button>
    }

    <!-- status bar -->
    <div class="status">
      @if (!store.compact()) {
      <button type="button" class="focus-mode" [attr.aria-pressed]="store.focusMode()" aria-label="Focus mode"
        [title]="store.focusMode() ? 'Exit focus mode and restore panels' : 'Focus mode — hide both panels'"
        (click)="store.toggleFocusMode()">
        <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true">
          <path [attr.d]="store.focusMode() ? 'M2 5h3V2M11 2v3h3M14 11h-3v3M5 14v-3H2' : 'M6 2H2v4M10 2h4v4M14 10v4h-4M6 14H2v-4'" />
        </svg>
        {{ store.focusMode() ? 'Exit focus' : 'Focus' }}
      </button>
      }
      <span>Zoom: {{ zoom() | number: '1.1-1' }}</span>
      @if (store.view() === 'geo' && cursor()) {
        <span>&bull; {{ cursor()![1] | number: '1.4-4' }}&deg;N, {{ cursor()![0] | number: '1.4-4' }}&deg;E</span>
      } @else if (store.view() === 'schematic') {
        <span>&bull; Schematic view</span>
      }
      <span>&bull; {{ store.visibleLayerCount() }} layers visible</span>
      @if (store.activeFeederNode(); as f) {
        <span class="feeder">&bull; Feeder: <strong>{{ f.name }}</strong> ({{ f.code }})</span>
      }
      @if (store.view() === 'schematic' && store.sldStatus(); as s) {
        <span class="sld-doc">&bull; Single-line diagram <strong data-testid="sld-active-feeder">{{ s.feeder ?? 'no feeder' }}</strong></span>
        @if (s.label) {
          <span class="save" [class]="'save ' + s.state" data-testid="sld-save-state" [attr.data-state]="s.state">&bull; {{ s.label }}</span>
        }
      }
      @if (store.loading()) { <span class="busy">&bull; loading...</span> }
      @if (store.overviewLoading() && store.view() === 'geo') { <span class="busy">&bull; loading network...</span> }
    </div>

    <!-- centre: what the canvas is waiting for, so an empty view is never silent -->
    @if (store.view() === 'geo' && store.loading() && !store.activeGeojson()) {
      <div class="map-note" role="status"><span class="spinner"></span>Loading the feeder...</div>
    }
  `,
  styleUrl: './map-view.component.css',
})
export class MapViewComponent implements AfterViewInit, OnDestroy {
  protected readonly store = inject(WorkspaceStore);
  private readonly api = inject(ApiService);
  private readonly zone = inject(NgZone);
  private readonly mapEl = viewChild.required<ElementRef<HTMLDivElement>>('mapEl');

  map: MlMap | null = null;
  private readonly scene = viewChild<SceneView>('scene');
  protected readonly threeD = computed(() => this.store.view() === 'geo' && this.store.threeD());
  /** Where this map looks, also while the 3D view is in front of it. */
  protected readonly flat = (): MapViewport | null => this.map && viewportOf(this.map);
  /** Where somebody wanted to go while the 3D view was still loading: it opens there. */
  protected readonly early = signal<[number, number] | null>(null);
  protected readonly scenePanel = computed(() => {
    const panel = this.panel();
    return panel === 'none' ? null : panel;
  });
  private maplibre: typeof import('maplibre-gl') | null = null;
  private framedData = false; // the first network data has been framed (see the effect in the constructor)
  private asked: MapCommand | null = null; // where to go, asked for before the map was there
  private popup: Popup | null = null;
  private lineStart: { id: string; lonlat: [number, number] } | null = null;
  private readonly subscription = this.store.mapCommands.subscribe((cmd) => this.runCommand(cmd));

  protected readonly basemaps = BASEMAPS;
  protected readonly zoom = signal(13);
  protected readonly bearing = signal(0);
  protected readonly cursor = signal<[number, number] | null>(null);
  protected readonly panel = signal<Panel>('none');
  /** Map settings panel (persisted): basemap and its brightness, symbol size, what is shown, scale bar, rotation. */
  protected readonly settings = signal<MapSettings>(loadMapSettings());
  protected readonly basemap = computed(() => this.settings().basemap);
  protected readonly labels = computed(() => this.settings().labels);
  protected readonly showOverview = computed(() => this.settings().overview);
  protected readonly symbolScales = SYMBOL_SCALES;
  protected readonly rasterBasemap = computed(() => this.settings().basemap !== 'none' && typeof BASEMAPS.find((b) => b.id === this.settings().basemap)?.style === 'object');
  private scaleControl: { remove?: () => void } | null = null;
  protected readonly searchOpen = this.store.searchOpen; // in the store: the shell moves the edge chips below it
  protected readonly results = signal<Place[]>([]);
  private readonly styleReady = signal(0);
  private readonly shownFilter = computed(() => [...this.store.mapSelection()]);

  /** Study overlay values joined onto the active feeder's features (same ids), plus the overlay's markers. */
  private readonly studyCollection = computed<FeatureCollection>(() => {
    const ov = this.store.studyOverlay();
    const fc = this.store.activeGeojson();
    if (!ov || !fc || this.store.view() !== 'geo' || ov.feeder !== this.store.activeFeeder()) return EMPTY;
    const byId = new Map(ov.values.map((v) => [v.id, v]));
    const features: any[] = [];
    for (const f of fc.features as any[]) {
      const v = byId.get(String(f.id ?? ''));
      if (v) features.push({ type: 'Feature', geometry: f.geometry, properties: { value: v.value, label: v.label ?? '' } });
    }
    for (const m of ov.markers?.features ?? []) {
      features.push({ type: 'Feature', geometry: m.geometry, properties: { marker: m.properties.kind, label: m.properties.label } });
    }
    return { type: 'FeatureCollection', features, bbox: null, properties: {} } as FeatureCollection;
  });
  protected readonly legendGradient = computed(() => {
    const stops = this.store.studyOverlay()?.legend.stops ?? [];
    if (stops.length < 2) return 'transparent';
    const lo = stops[0][0];
    const span = stops[stops.length - 1][0] - lo || 1;
    return `linear-gradient(to right, ${stops.map(([v, c]) => `${c} ${(((v - lo) / span) * 100).toFixed(1)}%`).join(', ')})`;
  });

  protected overlayLabel(name: string): string {
    return ({ voltage: 'Voltage', loading: 'Loading', delta_voltage: 'Voltage change', delta_loading: 'Loading change',
      hosting_kw: 'Hosting', placements: 'Banks', fault_margin: 'Margins', fault_current: 'Fault current',
      losses: 'Losses', n1_unserved: 'Unserved if it trips', unbalance: 'Unbalance',
      thd: 'Distortion (THD)', interruptions: 'Interruptions', coordination: 'Coordination margin',
      arc_flash: 'Arc flash', voltage_dip: 'Voltage dip', yearly_losses: 'Losses per year', island: 'Island' } as Record<string, string>)[name] ?? name;
  }

  protected switchOverlay(name: string): void {
    const ov = this.store.studyOverlay();
    if (ov) void this.store.showStudyOverlay(ov.study_id, name, ov.level ?? null, ov.feeder);
  }

  protected switchLevel(level: number): void {
    const ov = this.store.studyOverlay();
    if (ov) void this.store.showStudyOverlay(ov.study_id, ov.name, level, ov.feeder);
  }

  private paintStudy(): void {
    const map = this.map;
    const stops = this.store.studyOverlay()?.legend.stops;
    if (!map?.getLayer('gridplan-study-sections') || !stops?.length) return;
    const color: any = stops.length > 1
      ? ['interpolate', ['linear'], ['to-number', ['get', 'value']], ...stops.flat()]
      : stops[0][1];
    map.setPaintProperty('gridplan-study-sections', 'line-color', color);
    map.setPaintProperty('gridplan-study-points', 'circle-color', color);
  }

  constructor() {
    effect(() => {
      if (!this.threeD()) this.early.set(null);
    });
    effect(() => {
      this.styleReady();
      this.setData('gridplan-active', spreadStacked(this.store.activeGeojson() ?? EMPTY));
    });
    effect(() => {
      this.styleReady();
      this.setData('gridplan-study', this.studyCollection());
      this.paintStudy();
    });
    effect(() => {
      this.styleReady();
      this.setData('gridplan-others', this.store.view() === 'geo' ? spreadStacked(this.store.mapDetails() ?? EMPTY) : EMPTY);
    });
    effect(() => {
      this.styleReady();
      this.setData('gridplan-overview', this.store.view() === 'geo' ? (this.store.overview() ?? EMPTY) : EMPTY);
      this.setData('gridplan-substations', this.store.view() === 'geo' ? this.substationCollection() : EMPTY);
    });
    effect(() => {
      this.styleReady();
      this.setData('gridplan-hv', this.store.view() === 'geo' ? (this.store.gridOverview() ?? EMPTY) : EMPTY);
    });
    effect(() => {
      this.styleReady();
      const coords = this.store.route();
      this.setData('gridplan-route', coords && this.store.view() === 'geo' ? lineFc(coords) : EMPTY);
    });
    effect(() => {
      this.styleReady();
      // only the feeders ticked for the map in the Network hierarchy are drawn
      const shown = this.shownFilter();
      if (this.map?.getLayer('gridplan-overview-lines')) {
        this.map.setFilter('gridplan-overview-lines', ['all', ['==', ['get', 'layer'], 'section'], ['in', ['get', 'feeder'], ['literal', shown]]]);
        this.map.setFilter('gridplan-overview-sources', ['all', ['==', ['get', 'layer'], 'source'], ['in', ['get', 'feeder'], ['literal', shown]]]);
      }
    });
    effect(() => {
      this.styleReady();
      this.setData('gridplan-selection', this.selectionCollection());
    });
    effect(() => {
      // first data: frame it once (the map has no built-in location), unless a feeder is being opened
      this.styleReady();
      const features = this.store.overview()?.features ?? [];
      if (this.framedData || !features.length || !this.map || this.store.activeFeeder()) return;
      const bbox = featureBbox(features);
      if (bbox) {
        this.framedData = true;
        untracked(() => this.runCommand({ kind: 'fit', bbox }));
      }
    });
  }

  async ngAfterViewInit(): Promise<void> {
    const mod = await import('maplibre-gl');
    const ml = ((mod as any).default ?? mod) as typeof import('maplibre-gl'); // CommonJS bundle
    this.maplibre = ml;
    this.zone.runOutsideAngular(() => {
      const map = new ml.Map({
        container: this.mapEl().nativeElement,
        style: this.styleFor(this.store.view()),
        center: WORLD_VIEW.center,
        zoom: WORLD_VIEW.zoom,
        attributionControl: { compact: true },
        maxPitch: 60,
        maxZoom: MAX_ZOOM,
      });
      this.map = map;
      if (this.asked) this.runCommand(this.asked);
      Object.defineProperty(this.mapEl().nativeElement, 'maplibre', { value: map }); // for browser tests
      map.on('style.load', () => this.zone.run(() => this.installLayers()));
      map.on('move', () => this.zone.run(() => {
        this.zoom.set(map.getZoom());
        this.bearing.set(map.getBearing());
      }));
      map.on('moveend', () => this.zone.run(() => this.store.mapMoves.update((v) => v + 1)));
      this.store.mapViewport = () => viewportOf(this.shownMap() ?? map);
      this.store.pictures.geo = (px) => mapPicture(this.shownMap() ?? map, px);
      map.on('mousemove', (e) => this.zone.run(() => this.onMove(e)));
      map.on('click', (e) => this.zone.run(() => this.onClick(e)));
      map.on('contextmenu', () => this.zone.run(() => this.cancelTool()));
      for (const layer of ['gridplan-active-sections', 'gridplan-active-devices', 'gridplan-active-nodes', 'gridplan-substations-icons', 'gridplan-others-devices']) {
        map.on('mouseenter', layer, () => (map.getCanvas().style.cursor = 'pointer'));
        map.on('mouseleave', layer, () => (map.getCanvas().style.cursor = ''));
      }
    });
    window.addEventListener('keydown', this.onKey);
  }

  ngOnDestroy(): void {
    this.subscription.unsubscribe();
    window.removeEventListener('keydown', this.onKey);
    this.store.mapViewport = null;
    delete this.store.pictures.geo;
    this.map?.remove();
  }

  // ------------------------------------------------------------------ style & layers
  private styleFor(_view: string): any {
    return BASEMAPS.find((b) => b.id === this.basemap())?.style ?? BASEMAPS[0].style;
  }

  private applyStyle(view: string): void {
    this.map?.setStyle(this.styleFor(view), { diff: false });
  }

  protected setBasemap(id: string): void {
    this.update({ basemap: id });
    if (this.store.view() === 'geo') this.applyStyle('geo');
  }

  protected update(patch: Partial<MapSettings>): void {
    this.settings.set({ ...this.settings(), ...patch });
    saveMapSettings(this.settings());
    this.applySettings();
  }

  protected resetSettings(): void {
    const basemapChanged = this.settings().basemap !== DEFAULT_MAP_SETTINGS.basemap;
    this.settings.set({ ...DEFAULT_MAP_SETTINGS });
    saveMapSettings(this.settings());
    if (basemapChanged && this.store.view() === 'geo') this.applyStyle('geo');
    else this.applySettings();
  }

  /** Apply every setting that does not need a new style: called after each change and after each style load. */
  private applySettings(): void {
    const map = this.map;
    if (!map) return;
    const s = this.settings();
    this.applyLabelVisibility();
    this.applyOverviewVisibility();
    if (map.getLayer('gridplan-active-nodes')) map.setLayoutProperty('gridplan-active-nodes', 'visibility', s.nodes ? 'visible' : 'none');
    for (const id of ['osm', 'esri']) {
      if (map.getLayer(id)) map.setPaintProperty(id, 'raster-opacity', s.basemapOpacity);
    }
    for (const id of ['gridplan-active-devices', 'gridplan-others-devices', 'gridplan-active-leaders', 'gridplan-others-leaders']) {
      if (map.getLayer(id)) map.setLayoutProperty(id, 'icon-size', deviceIconSize(s.symbolScale));
    }
    if (s.rotate) {
      map.dragRotate.enable();
      map.touchZoomRotate.enableRotation();
    } else {
      map.dragRotate.disable();
      map.touchZoomRotate.disableRotation();
      map.easeTo({ bearing: 0, pitch: 0 });
    }
    if (s.scaleBar && !this.scaleControl && this.maplibre) {
      const control = new this.maplibre.ScaleControl({ unit: 'metric', maxWidth: 120 });
      map.addControl(control, 'bottom-left');
      this.scaleControl = { remove: () => map.removeControl(control) };
    } else if (!s.scaleBar && this.scaleControl) {
      this.scaleControl.remove?.();
      this.scaleControl = null;
    }
  }

  private async installLayers(): Promise<void> {
    const map = this.map;
    if (!map) return;
    this.tintRoads();
    await this.loadIcons();
    const sources = ['gridplan-hv', 'gridplan-overview', 'gridplan-others', 'gridplan-active', 'gridplan-route', 'gridplan-substations', 'gridplan-highlight', 'gridplan-draft', 'gridplan-selection', 'gridplan-study'];
    for (const id of sources) {
      if (!map.getSource(id)) map.addSource(id, { type: 'geojson', data: EMPTY as any, promoteId: undefined });
    }
    const phaseColor: any = ['match', ['get', 'phase'], ...PHASE_COLORS.flat(), '#1f2a37'];
    const add = (layer: any) => {
      if (!map.getLayer(layer.id)) map.addLayer(layer);
    };
    // the grid above the feeders: under everything else, wider and in the voltage's colour
    add({ id: 'gridplan-hv-lines', type: 'line', source: 'gridplan-hv', filter: ['==', ['get', 'layer'], 'hv_line'],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': HV_COLOR, 'line-width': ['interpolate', ['linear'], ['zoom'], 9, 1.2, 14, 3, 20, 6], 'line-opacity': 0.8,
        'line-dasharray': ['case', ['get', 'underground'], ['literal', [2, 1.5]], ['literal', [1, 0]]] } });
    add({ id: 'gridplan-hv-labels', type: 'symbol', source: 'gridplan-hv', minzoom: 11, filter: ['==', ['get', 'layer'], 'hv_line'],
      layout: { 'symbol-placement': 'line', 'symbol-spacing': 420, 'text-field': ['concat', ['to-string', ['get', 'kv']], ' kV'],
        'text-font': FONT, 'text-size': 11 },
      paint: { 'text-color': HV_COLOR, 'text-halo-color': '#fff', 'text-halo-width': 1.6 } });
    add({ id: 'gridplan-overview-lines', type: 'line', source: 'gridplan-overview', filter: ['==', ['get', 'layer'], 'section'],
      paint: { 'line-color': '#0f766e', 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 0.8, 16, 2.4], 'line-opacity': 0.75 } });
    add({ id: 'gridplan-overview-sources', type: 'symbol', source: 'gridplan-overview', filter: ['==', ['get', 'layer'], 'source'],
      layout: { 'icon-image': 'sym-grid', 'icon-size': ['interpolate', ['linear'], ['zoom'], 10, 0.25, 16, 0.7],
        'icon-allow-overlap': true, 'icon-ignore-placement': true } });
    // devices of the other ticked feeders (clicking one makes its feeder the active one)
    // connectors of device drops (devices at one spot hang below the line; map-stacking.ts)
    for (const [id, source] of [['gridplan-others-leaders', 'gridplan-others'], ['gridplan-active-leaders', 'gridplan-active']] as const) {
      add({ id, type: 'symbol', source, minzoom: DEVICE_MIN_ZOOM, filter: ['==', ['get', 'layer'], 'leader'],
        layout: { 'icon-image': ['concat', 'leader-', ['to-string', ['get', 'len']]], 'icon-anchor': 'top',
          'icon-size': deviceIconSize(this.settings().symbolScale), 'icon-allow-overlap': true, 'icon-ignore-placement': true } });
    }
    add({ id: 'gridplan-others-devices', type: 'symbol', source: 'gridplan-others', minzoom: DEVICE_MIN_ZOOM, filter: ['==', ['get', 'layer'], 'device'],
      layout: {
        'icon-image': ['match', ['get', 'type'], ...Object.entries(DEVICE_ICONS).flatMap(([k, v]) => [k, `sym-${v}`]), 'sym-node'],
        'icon-size': deviceIconSize(this.settings().symbolScale),
        'icon-offset': STACK_ICON_OFFSET,
        'icon-allow-overlap': true, 'icon-ignore-placement': true },
      paint: { 'icon-opacity': ['case', ['==', ['get', 'state'], 'open'], 0.45, 0.85] } });
    add({ id: 'gridplan-route', type: 'line', source: 'gridplan-route',
      paint: { 'line-color': '#228be6', 'line-width': 4, 'line-opacity': 0.6, 'line-dasharray': [2, 1.5] } });
    // validation finding highlight, in the finding's severity colour
    add({ id: 'gridplan-highlight', type: 'line', source: 'gridplan-highlight', layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': ['coalesce', ['get', 'color'], '#e03131'], 'line-width': ['interpolate', ['linear'], ['zoom'], 12, 10, 20, 22], 'line-opacity': 0.45 } });
    add({ id: 'gridplan-highlight-points', type: 'symbol', source: 'gridplan-highlight', filter: ['==', ['geometry-type'], 'Point'],
      layout: { 'icon-image': ['concat', 'hl-ring-', ['coalesce', ['get', 'sev'], 'warning']], 'icon-size': deviceIconSize(1),
        'icon-offset': STACK_ICON_OFFSET, 'icon-allow-overlap': true, 'icon-ignore-placement': true } });
    add({ id: 'gridplan-selection-line', type: 'line', source: 'gridplan-selection', filter: ['==', ['geometry-type'], 'LineString'],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': '#1a8754', 'line-width': ['interpolate', ['linear'], ['zoom'], 12, 7, 20, 16], 'line-opacity': 0.28 } });
    add({ id: 'gridplan-selection-point', type: 'circle', source: 'gridplan-selection', filter: ['==', ['geometry-type'], 'Point'],
      paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], 12, 9, 18, 20], 'circle-color': '#1a8754', 'circle-opacity': 0.16,
        'circle-stroke-color': '#1a8754', 'circle-stroke-width': 2 } });
    add({ id: 'gridplan-active-casing', type: 'line', source: 'gridplan-active', filter: ['==', ['get', 'layer'], 'section'],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': '#ffffff', 'line-width': ['interpolate', ['linear'], ['zoom'], 12, 2.5, 20, 8] } });
    add({ id: 'gridplan-active-sections', type: 'line', source: 'gridplan-active', filter: ['==', ['get', 'layer'], 'section'],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': phaseColor, 'line-width': ['interpolate', ['linear'], ['zoom'], 12, 1.2, 20, 4],
        'line-dasharray': ['case', ['get', 'open'], ['literal', [1.5, 1.5]], ['literal', [1, 0]]] } });
    add({ id: 'gridplan-cable-symbols', type: 'symbol', source: 'gridplan-active', minzoom: DEVICE_MIN_ZOOM,
      filter: ['all', ['==', ['get', 'layer'], 'section'], ['==', ['get', 'conductor'], 'cable'], ['>', ['coalesce', ['get', 'length_m'], 0], 8]],
      layout: { 'symbol-placement': 'line-center', 'icon-image': 'sym-cable', 'icon-size': ['interpolate', ['linear'], ['zoom'], DEVICE_MIN_ZOOM, 0.5, 21, 0.9, MAX_ZOOM, 1.2],
        'icon-rotation-alignment': 'map', 'icon-rotate': 90, 'icon-allow-overlap': true } });
    add({ id: 'gridplan-active-nodes', type: 'circle', source: 'gridplan-active', minzoom: NODE_MIN_ZOOM, filter: ['==', ['get', 'layer'], 'node'],
      paint: { 'circle-radius': ['interpolate', ['linear'], ['zoom'], NODE_MIN_ZOOM, 3, MAX_ZOOM, 5], 'circle-color': '#1f2a37',
        'circle-stroke-color': '#fff', 'circle-stroke-width': 1 } });
    add({ id: 'gridplan-draft', type: 'line', source: 'gridplan-draft', paint: { 'line-color': '#1a8754', 'line-width': 2, 'line-dasharray': [2, 2] } });
    // Gridwright Study overlay: sections and points coloured by value (legend stops), markers on top
    add({ id: 'gridplan-study-sections', type: 'line', source: 'gridplan-study',
      filter: ['all', ['==', ['geometry-type'], 'LineString'], ['!', ['has', 'marker']]],
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: { 'line-color': '#868e96', 'line-width': ['interpolate', ['linear'], ['zoom'], 11, 3, 16, 6, 20, 12], 'line-opacity': 0.9 } });
    add({ id: 'gridplan-study-points', type: 'circle', source: 'gridplan-study',
      filter: ['all', ['==', ['geometry-type'], 'Point'], ['!', ['has', 'marker']]],
      paint: { 'circle-color': '#868e96', 'circle-radius': ['interpolate', ['linear'], ['zoom'], 11, 2.5, 16, 5, 20, 8],
        'circle-stroke-color': '#ffffff', 'circle-stroke-width': 0.8 } });
    add({ id: 'gridplan-study-markers', type: 'circle', source: 'gridplan-study', filter: ['has', 'marker'],
      paint: { 'circle-radius': 9, 'circle-opacity': 0.9, 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 2, 'circle-color': MARKER_COLORS } });
    add({ id: 'gridplan-study-labels', type: 'symbol', source: 'gridplan-study', filter: ['has', 'marker'],
      layout: { 'text-field': MARKER_TEXT, 'text-font': FONT, 'text-size': 11, 'text-offset': [0, -1.6], 'text-anchor': 'bottom',
        'text-optional': true },
      paint: { 'text-color': '#1f2a37', 'text-halo-color': '#ffffff', 'text-halo-width': 1.6 } });
    add({ id: 'gridplan-active-devices', type: 'symbol', source: 'gridplan-active', minzoom: DEVICE_MIN_ZOOM, filter: ['==', ['get', 'layer'], 'device'],
      layout: {
        'icon-image': ['match', ['get', 'type'], ...Object.entries(DEVICE_ICONS).flatMap(([k, v]) => [k, `sym-${v}`]), 'sym-node'],
        'icon-size': deviceIconSize(this.settings().symbolScale),
        'icon-offset': STACK_ICON_OFFSET,
        'icon-allow-overlap': true, 'icon-ignore-placement': true,
        'text-field': ['step', ['zoom'], '', 18, ['coalesce', ['get', 'label'], ['get', 'id']]],
        'text-font': FONT, 'text-size': 10, 'text-anchor': 'left', 'text-offset': STACK_TEXT_OFFSET, 'text-optional': true,
        visibility: 'visible',
      },
      paint: { 'icon-opacity': ['case', ['==', ['get', 'state'], 'open'], 0.55, 1], 'text-color': '#334', 'text-halo-color': '#fff', 'text-halo-width': 1.2 } });
    add({ id: 'gridplan-active-source', type: 'symbol', source: 'gridplan-active', filter: ['==', ['get', 'layer'], 'source'],
      layout: { 'icon-image': 'sym-grid', 'icon-size': ['interpolate', ['linear'], ['zoom'], 11, 0.35, 18, 1.1], 'icon-allow-overlap': true,
        'text-field': ['coalesce', ['get', 'label'], ''], 'text-font': FONT, 'text-size': 11, 'text-offset': [0, 2.4], 'text-optional': true },
      paint: { 'text-halo-color': '#fff', 'text-halo-width': 1.5 } });
    add({ id: 'gridplan-substations-icons', type: 'symbol', source: 'gridplan-substations',
      layout: { 'icon-image': 'sym-grid', 'icon-size': ['interpolate', ['linear'], ['zoom'], 10, 0.25, 16, 0.7], 'icon-allow-overlap': true,
        'text-field': ['get', 'name'], 'text-font': FONT, 'text-size': 11, 'text-offset': [0, 2], 'text-optional': true },
      paint: { 'text-color': '#1f2a37', 'text-halo-color': '#fff', 'text-halo-width': 1.5 } });
    this.styleReady.update((v) => v + 1);
    this.applySettings();
  }

  /** Blue-grey roads like a planning basemap. */
  private tintRoads(): void {
    const map = this.map;
    if (!map || this.store.view() !== 'geo' || this.basemap() !== 'positron') return;
    for (const layer of map.getStyle().layers ?? []) {
      if (layer.type === 'line' && /highway|road|street|motorway|trunk|primary|secondary|tertiary|minor/.test(layer.id)) {
        try {
          map.setPaintProperty(layer.id, 'line-color', '#adbccd');
        } catch { /* layer without line-color */ }
      }
    }
  }

  private async loadIcons(): Promise<void> {
    const map = this.map;
    if (!map) return;
    await Promise.all(
      Object.entries(SYMBOLS).map(async ([id, svg]) => {
        const name = `sym-${id}`;
        if (map.hasImage(name)) return;
        const image = await rasterise(svg, 96);
        if (!map.hasImage(name)) map.addImage(name, image, { pixelRatio: 2 });
      }),
    );
    for (const [sev, rgb] of [['error', [224, 49, 49]], ['warning', [240, 140, 0]], ['info', [28, 126, 214]]] as const) {
      if (!map.hasImage(`hl-ring-${sev}`)) map.addImage(`hl-ring-${sev}`, ringImage(rgb));
    }
    for (let len = 1; len <= MAX_SLOT; len++) {
      if (!map.hasImage(`leader-${len}`)) map.addImage(`leader-${len}`, leaderImage(len));
    }
  }

  private setData(source: string, data: FeatureCollection): void {
    const src = this.map?.getSource(source) as GeoJSONSource | undefined;
    src?.setData(data as any);
  }

  /** The selected device (a point) or, for a conductor, its section line. */
  private selectionCollection(): FeatureCollection {
    const sel = this.store.selected();
    const features = this.store.activeGeojson()?.features ?? [];
    if (!sel) return EMPTY;
    const uid = `${sel.type}:${sel.id}`;
    const hit = features.find((f) => f.id === uid) ?? features.find((f) => f.properties['layer'] === 'section' && f.properties['devices']?.includes(uid));
    return { type: 'FeatureCollection', features: hit ? [hit] : [], bbox: null, properties: {} };
  }

  private substationCollection(): FeatureCollection {
    const features = flatten(this.store.tree())
      .filter((n) => n.level === 'substation' && n.location)
      .map((n) => ({ type: 'Feature' as const, id: n.code, geometry: { type: 'Point' as const, coordinates: n.location! },
        properties: { code: n.code, name: n.name, layer: 'substation' } }));
    return { type: 'FeatureCollection', features, bbox: null, properties: {} };
  }

  protected applyLabelVisibility(): void {
    if (!this.map?.getLayer('gridplan-active-devices')) return;
    this.map.setLayoutProperty('gridplan-active-devices', 'text-field',
      this.labels() ? ['step', ['zoom'], '', 18, ['coalesce', ['get', 'label'], ['get', 'id']]] : '');
  }

  protected applyOverviewVisibility(): void {
    const shown: [string, boolean][] = [
      ['gridplan-overview-lines', this.showOverview()], ['gridplan-overview-sources', this.showOverview()],
      ['gridplan-hv-lines', this.settings().hvLines], ['gridplan-hv-labels', this.settings().hvLines],
    ];
    for (const [layer, on] of shown) {
      if (this.map?.getLayer(layer)) this.map.setLayoutProperty(layer, 'visibility', on ? 'visible' : 'none');
    }
  }

  // ------------------------------------------------------------------ commands from the store
  private runCommand(cmd: MapCommand): void {
    const map = this.map;
    if (cmd.kind === 'clearances') {
      this.panel.set('clearances');
      return;
    }
    if (this.threeD()) { // the 3D view does it, and hands its camera back
      if (cmd.kind === 'fly' && !this.scene()?.map) this.early.set(cmd.lonlat);
      return;
    }
    if (!map) {
      if (cmd.kind === 'fit' || cmd.kind === 'fly' || cmd.kind === 'look') this.asked = cmd;
      return;
    }
    if (cmd.kind === 'look') {
      map.jumpTo({ center: cmd.center, zoom: Math.min(MAX_ZOOM, cmd.zoom) });
    } else if (cmd.kind === 'fit') {
      const [w, s, e, n] = cmd.bbox;
      // up to zoom 19 so devices (shown from 18) are visible
      if (w === e && s === n) map.flyTo({ center: [w, s], zoom: 19 });
      else map.fitBounds([[w, s], [e, n]], { padding: 80, maxZoom: 19, duration: 800 });
    } else if (cmd.kind === 'fly') {
      map.flyTo({ center: cmd.lonlat, zoom: cmd.zoom ?? 16 });
    } else if (cmd.kind === 'zoom') {
      if (this.store.view() !== 'geo') return; // the SLD view zooms its diagram
      if (cmd.level !== undefined) map.easeTo({ zoom: Math.max(0, Math.min(MAX_ZOOM, cmd.level)) });
      else if (cmd.step === 1) map.zoomIn();
      else if (cmd.step === -1) map.zoomOut();
    } else if (cmd.kind === 'clear_selection') {
      this.setData('gridplan-highlight', EMPTY);
    } else if (cmd.kind === 'highlight') {
      if (this.store.view() !== 'geo') return; // the SLD view shows it in the diagram
      // finding refs: devices `<type>:<id>`, sections `section:<id>` (conductors are their section), nodes `node:<id>`
      const ids = new Set(findingRefs(cmd.ids));
      const color = cmd.severity === 'error' ? '#e03131' : cmd.severity === 'info' ? '#1c7ed6' : '#f08c00';
      // from the drawn data: devices carry their place in a drop (`slot`), so the ring sits on the drawn symbol
      const sev = cmd.severity ?? 'warning';
      const features = spreadStacked(this.store.activeGeojson() ?? EMPTY).features
        .filter((f) => {
          const p = f.properties;
          return ids.has(String(f.id)) || ids.has(`${p['layer']}:${p['id']}`) || (p['layer'] === 'device' && ids.has(`${p['type']}:${p['id']}`));
        })
        .map((f) => ({ ...f, properties: { ...f.properties, color, sev } }));
      this.setData('gridplan-highlight', { type: 'FeatureCollection', features, bbox: null, properties: {} });
      if (!features.length && cmd.ids.length) this.store.notify('Not drawn on the map (only in the network data)', 'info');
      const coords = features.flatMap((f) => (f.geometry.type === 'Point' ? [f.geometry.coordinates as number[]] : (f.geometry.coordinates as number[][])));
      if (coords.length) {
        const xs = coords.map((c) => c[0]);
        const ys = coords.map((c) => c[1]);
        this.runCommand({ kind: 'fit', bbox: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] });
      }
    }
  }

  // ------------------------------------------------------------------ controls
  /** Back to the default view: Schematic — fit the open diagram; map — the active feeder, else every ticked feeder,
   *  else the default view of the city; north up, no tilt. */
  protected recenter(): void {
    if (this.store.view() === 'schematic') {
      const code = this.store.activeFeeder();
      if (code) this.store.sldFocus.next(code);
      return;
    }
    const map = this.shownMap();
    if (!map) return;
    if (!this.threeD()) map.easeTo({ bearing: 0, pitch: 0, duration: 0 });
    const code = this.store.activeFeeder();
    if (code) {
      void this.store.focusFeeder(code, 'geo', true);
      return;
    }
    const shown = new Set(this.store.mapSelection());
    const all = this.store.overview()?.features ?? [];
    const bbox = featureBbox(all.filter((f) => shown.has(String(f.properties['feeder'] ?? '')))) ?? featureBbox(all);
    if (bbox) this.store.mapCommands.next({ kind: 'fit', bbox });
    else map.flyTo({ center: WORLD_VIEW.center, zoom: WORLD_VIEW.zoom });
  }

  protected resetNorth(): void {
    this.shownMap()?.easeTo({ bearing: 0, pitch: this.threeD() ? 60 : 0 });
  }

  /** The map on screen: this one, or the 3D view's. */
  protected shownMap(): MlMap | null {
    return this.threeD() ? (this.scene()?.map ?? null) : this.map;
  }

  /** Zoom, compass and position of the 3D view's camera, for the controls they share. */
  protected followed(move: CameraMove): void {
    this.zoom.set(move.zoom);
    this.bearing.set(move.bearing);
    if (move.cursor) this.cursor.set(move.cursor);
  }

  /** View bar's "fit": frame the active feeder again. */
  protected fitFeeder(): void {
    const code = this.store.activeFeeder();
    if (code) void this.store.focusFeeder(code, 'geo', true);
  }

  protected cancelTool(): void {
    this.store.activeTool.set(null);
    this.store.mapPlacing.set(false);
    this.lineStart = null;
    this.setData('gridplan-draft', EMPTY);
  }

  /** The SLD view draws the feeders ticked for it; with none ticked, the feeder nearest the centre of the map. */
  protected showSchematic(): void {
    if (this.store.view() === 'schematic') return;
    const pick = this.store.activeFeeder() || this.store.sldSelection().size ? null : this.feederInView();
    void this.store.setView('schematic', pick);
  }

  private feederInView(): string | null {
    const center = this.shownMap()?.getCenter();
    const shown = this.store.mapSelection();
    let best: string | null = null;
    let bestDistance = Infinity;
    for (const f of center ? (this.store.overview()?.features ?? []) : []) {
      const code = f.properties['feeder'] as string | undefined;
      if (!code || !shown.has(code) || !this.store.canShow(code, 'schematic')) continue;
      const points = (f.geometry.type === 'Point' ? [f.geometry.coordinates] : f.geometry.coordinates) as number[][];
      for (const [lon, lat] of points) {
        const d = (lon - center!.lng) ** 2 + (lat - center!.lat) ** 2;
        if (d < bestDistance) [bestDistance, best] = [d, code];
      }
    }
    return best;
  }

  protected togglePanel(panel: Panel): void {
    this.panel.set(this.panel() === panel ? 'none' : panel);
  }

  protected locate(): void {
    navigator.geolocation?.getCurrentPosition(
      (pos) => this.shownMap()?.flyTo({ center: [pos.coords.longitude, pos.coords.latitude], zoom: 16 }),
      () => this.store.notify('Location is not available', 'error'),
    );
  }

  protected async search(q: string): Promise<void> {
    if (q.trim().length < 2) return;
    const center = this.shownMap()?.getCenter();
    this.results.set(await firstValueFrom(this.api.searchPlaces(q, center ? [center.lng, center.lat] : undefined)).catch(() => []));
    if (!this.results().length) this.store.notify(`Nothing found for "${q}"`, 'info');
  }

  protected pick(place: Place): void {
    this.searchOpen.set(false);
    this.results.set([]);
    if (place.kind === 'feeder_area' && place.ref) {
      void this.store.focusFeeder(place.ref, 'geo');
      return;
    }
    if (this.store.view() !== 'geo') void this.store.setView('geo');
    this.store.mapCommands.next({ kind: 'fly', lonlat: place.lonlat, zoom: 16 });
  }

  protected toolHint(tool: ToolDef): string {
    switch (tool.behaviour) {
      case 'substation': return `${tool.label}: click on the map`;
      case 'node': return `${tool.label}: click to add`;
      case 'line': return this.lineStart ? `${tool.label}: click the end point` : `${tool.label}: click a start node`;
      case 'device': return `${tool.label}: click a section`;
      case 'load': return `${tool.label}: click a node`;
      default: return tool.label;
    }
  }

  private readonly onKey = (e: KeyboardEvent) => {
    if (e.key !== 'Escape') return;
    this.zone.run(() => (this.store.activeTool() ? this.cancelTool() : this.store.selected.set(null)));
  };

  // ------------------------------------------------------------------ interaction
  private onMove(e: MapMouseEvent): void {
    this.cursor.set([e.lngLat.lng, e.lngLat.lat]);
    if (this.lineStart) {
      this.setData('gridplan-draft', lineFc([this.lineStart.lonlat, [e.lngLat.lng, e.lngLat.lat]]));
    }
  }

  private pickFeature(e: MapMouseEvent, layers: string[]): MapGeoJSONFeature | undefined {
    const map = this.map!;
    const box: [[number, number], [number, number]] = [[e.point.x - 8, e.point.y - 8], [e.point.x + 8, e.point.y + 8]];
    return map.queryRenderedFeatures(box, { layers: layers.filter((l) => map.getLayer(l)) })[0];
  }

  private async onClick(e: MapMouseEvent): Promise<void> {
    const lonlat: [number, number] = [e.lngLat.lng, e.lngLat.lat];
    const placing = this.store.placingSubstation();
    if (placing) {
      await this.locateSubstation(placing, lonlat);
      return;
    }
    const tool = this.store.activeTool();
    if (tool) {
      await this.applyTool(tool, e, lonlat);
      return;
    }
    if (this.store.mapPan()) return; // Pan tool: the map only moves
    const feature = this.pickFeature(e, ['gridplan-active-devices', 'gridplan-active-source', 'gridplan-active-nodes', 'gridplan-active-sections', 'gridplan-others-devices', 'gridplan-substations-icons', 'gridplan-overview-lines', 'gridplan-hv-lines']);
    this.popup?.remove();
    if (!feature) {
      this.store.selected.set(null);
      return;
    }
    const p = feature.properties as Record<string, any>;
    if (feature.layer.id === 'gridplan-others-devices' && p['feeder']) {
      await this.store.focusFeeder(p['feeder'], 'geo', false);
      this.store.selected.set({ type: p['type'], id: p['id'] });
      return;
    }
    if (feature.layer.id === 'gridplan-active-devices') {
      this.store.selected.set({ type: p['type'], id: p['id'] });
      return;
    }
    if (feature.layer.id === 'gridplan-active-sections') {
      // A section's properties are its conductor's (cable or overhead line).
      const devices: string[] = typeof p['devices'] === 'string' ? JSON.parse(p['devices']) : (p['devices'] ?? []);
      const uid = devices.find((d) => d.startsWith('cable:') || d.startsWith('overhead_line:')) ?? devices[0];
      if (uid) {
        const cut = uid.indexOf(':');
        this.store.selected.set({ type: uid.slice(0, cut), id: uid.slice(cut + 1) });
        return;
      }
    }
    this.store.selected.set(null);
    this.showPopup(feature, lonlat);
  }

  private showPopup(feature: MapGeoJSONFeature, lonlat: [number, number]): void {
    const ml = this.maplibre;
    if (!ml || !this.map) return;
    const p = feature.properties as Record<string, any>;
    if (feature.layer.id === 'gridplan-overview-lines' && p['feeder']) {
      void this.store.focusFeeder(p['feeder'], 'geo', false);
      return;
    }
    if (feature.layer.id === 'gridplan-substations-icons') {
      this.store.notify(`${p['name']} (${p['code']}): ask the assistant to create a feeder from it`, 'info');
      return;
    }
    const rows = Object.entries(p)
      .filter(([k, v]) => v !== null && v !== '' && !['layer', 'devices'].includes(k))
      .map(([k, v]) => `<tr><th>${escapeHtml(k.replace(/_/g, ' '))}</th><td>${escapeHtml(String(v))}</td></tr>`)
      .join('');
    this.popup?.remove();
    const node = document.createElement('div');
    node.innerHTML = `<div class="popup"><strong>${escapeHtml(String(p['type'] ?? p['layer']))} ${escapeHtml(String(p['id'] ?? ''))}</strong><table>${rows}</table></div>`;
    this.popup = new ml.Popup({ maxWidth: '320px' }).setLngLat(lonlat).setDOMContent(node).addTo(this.map);
  }

  // ------------------------------------------------------------------ manual editing
  private newId(prefix: string): string {
    return `${this.store.activeFeeder()}:${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1296).toString(36)}`;
  }

  /** Map tools place nodes at map positions; the Schematic view has its own tools (SldViewComponent). */
  private nodeProps(lonlat: [number, number]): Record<string, unknown> {
    return { lonlat };
  }

  private async applyTool(tool: ToolDef, e: MapMouseEvent, lonlat: [number, number]): Promise<void> {
    switch (tool.behaviour) {
      case 'substation':
        return this.placeSubstation(lonlat);
      case 'node': {
        const id = this.newId('N');
        await this.store.applyCommands([{ op: 'add_node', node: { id, ...this.nodeProps(lonlat), label: tool.id === 'bus' ? 'BUS' : null } }], `Added ${tool.label.toLowerCase()} ${id}`);
        return;
      }
      case 'line':
        return this.drawLine(tool, e, lonlat);
      case 'device': {
        const section = this.pickFeature(e, ['gridplan-active-sections']);
        if (!section) return this.store.notify('Click on a section of the active feeder', 'info');
        const sp = section.properties as Record<string, any>;
        const isTie = tool.id === 'tie';
        await this.store.applyCommands([{ op: 'add_device', device: {
          id: this.newId(tool.id.toUpperCase().slice(0, 3)), type: tool.deviceType, section_id: sp['id'],
          location: tool.location ?? 'body', equipment_id: this.store.equipmentFor(tool) ?? null,
          phase: isTie ? 'NONE' : ['breaker', 'switch', 'fuse', 'recloser', 'sectionalizer'].includes(tool.deviceType!) ? sp['phase'] : null,
          state: isTie ? 'open' : 'closed' } }], `Added ${tool.label.toLowerCase()} on ${sp['id']}`);
        return;
      }
      case 'load':
        return this.placeLoad(tool, e);
    }
  }

  /** Give a substation created without a position (e.g. a place name that was not found) its location. */
  private async locateSubstation(ss: { code: string; name: string }, lonlat: [number, number]): Promise<void> {
    try {
      await firstValueFrom(this.api.updateHierarchy('substation', ss.code, { location: lonlat }));
      this.store.placingSubstation.set(null);
      await this.store.refreshTree();
      this.store.notify(`${ss.name} placed on the map`, 'success');
      this.map?.easeTo({ center: lonlat, zoom: Math.max(this.map.getZoom(), 16) });
    } catch (err: any) {
      this.store.notify(err?.error?.detail ?? 'Could not set the location', 'error');
    }
  }

  private async placeSubstation(lonlat: [number, number]): Promise<void> {
    const name = window.prompt('Substation name (e.g. ELM GROVE GRID)');
    if (!name) return;
    const subRegions = flatten(this.store.tree()).filter((n) => n.level === 'sub_region' && n.code !== 'UNASSIGNED');
    const choice = window.prompt(
      `Sub-region code (optional; leave empty to assign later)${subRegions.length ? `: ${subRegions.map((s) => s.code).slice(0, 8).join(', ')}` : ''}`,
      '',
    );
    if (choice === null) return;
    try {
      const payload: Record<string, unknown> = { name, location: lonlat };
      if (choice.trim()) payload['sub_region_code'] = choice.trim().toUpperCase();
      await firstValueFrom(this.api.createHierarchy('substation', payload));
      await this.store.refreshTree();
      this.store.notify(`Substation ${name.toUpperCase()} created. Ask the assistant to build a feeder from it.`, 'success');
      this.cancelTool();
    } catch (err: any) {
      this.store.notify(err?.error?.detail ?? 'Could not create the substation', 'error');
    }
  }

  private async drawLine(tool: ToolDef, e: MapMouseEvent, lonlat: [number, number]): Promise<void> {
    const node = this.pickFeature(e, ['gridplan-active-nodes', 'gridplan-active-source']);
    if (!this.lineStart) {
      if (!node) return this.store.notify('Start the line on an existing node (zoom in to see nodes)', 'info');
      const coords = (node.geometry as any).coordinates as [number, number];
      const id = node.layer.id === 'gridplan-active-source' ? this.store.activeGeojson()?.features.find((f) => f.properties['head'])?.properties['id'] : (node.properties as any)['id'];
      if (!id) return;
      this.lineStart = { id, lonlat: coords };
      return;
    }
    const commands: Record<string, unknown>[] = [];
    let endId: string;
    let endLonlat = lonlat;
    if (node && (node.properties as any)['id'] !== this.lineStart.id) {
      endId = (node.properties as any)['id'];
      endLonlat = (node.geometry as any).coordinates;
    } else {
      endId = this.newId('N');
      commands.push({ op: 'add_node', node: { id: endId, ...this.nodeProps(lonlat) } });
    }
    const sectionId = this.newId('S');
    const length = this.store.view() === 'geo' ? pathLength([this.lineStart.lonlat, endLonlat]) : 50;
    commands.push(
      { op: 'add_section', section: { id: sectionId, from_node: this.lineStart.id, to_node: endId, phase: tool.id === 'tap' ? 'A' : 'ABC' } },
      { op: 'add_device', device: { id: sectionId, type: tool.deviceType, section_id: sectionId, location: 'body',
        equipment_id: this.store.equipmentFor(tool) ?? null, length_m: Math.max(1, Math.round(length * 10) / 10) } },
    );
    const ok = await this.store.applyCommands(commands, `Added ${tool.label.toLowerCase()} (${length.toFixed(0)} m)`);
    this.lineStart = ok ? { id: endId, lonlat: endLonlat } : this.lineStart; // keep drawing from the end
    this.setData('gridplan-draft', EMPTY);
  }

  private async placeLoad(tool: ToolDef, e: MapMouseEvent): Promise<void> {
    const node = this.pickFeature(e, ['gridplan-active-nodes']);
    if (!node) return this.store.notify('Click a node to connect the load', 'info');
    const kva = Number(window.prompt('Load in kVA', '10'));
    if (!kva || kva <= 0) return;
    const at = (node.properties as any)['id'];
    const coords = (node.geometry as any).coordinates as [number, number];
    const loadNode = this.newId('N');
    const sectionId = this.newId('S');
    const deviceId = this.newId('LD');
    const offset: [number, number] = this.store.view() === 'geo' ? [coords[0] + 0.00008, coords[1] - 0.00006] : [coords[0] + 0.0004, coords[1] - 0.0008];
    await this.store.applyCommands([
      { op: 'add_node', node: { id: loadNode, ...this.nodeProps(offset) } },
      { op: 'add_section', section: { id: sectionId, from_node: at, to_node: loadNode, phase: 'ABC' } },
      { op: 'add_device', device: { id: deviceId, type: 'spot_load', section_id: sectionId } },
      { op: 'add_load', load: { device_id: deviceId, customer_id: `${deviceId}-C1`, consumer_class: tool.id === 'customer' ? 'Domestic' : 'MIX', kva, power_factor_pct: 95, phase: 'ABC' } },
    ], `Added ${kva} kVA load`);
  }
}

// ------------------------------------------------------------------ helpers
function lineFc(coords: [number, number][]): FeatureCollection {
  if (coords.length < 2) return EMPTY;
  return { type: 'FeatureCollection', bbox: null, properties: {},
    features: [{ type: 'Feature', id: 'line', geometry: { type: 'LineString', coordinates: coords }, properties: {} }] };
}

function haversine(a: [number, number], b: [number, number]): number {
  const r = 6371008.8;
  const toRad = Math.PI / 180;
  const dLat = (b[1] - a[1]) * toRad;
  const dLon = (b[0] - a[0]) * toRad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[1] * toRad) * Math.cos(b[1] * toRad) * Math.sin(dLon / 2) ** 2;
  return 2 * r * Math.asin(Math.sqrt(h));
}

export function pathLength(points: [number, number][]): number {
  let total = 0;
  for (let i = 1; i < points.length; i++) total += haversine(points[i - 1], points[i]);
  return total;
}

function escapeHtml(text: string): string {
  return text.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!);
}

/** Render an SVG symbol to an ImageData (black strokes on a white box, like a printed SLD symbol). */
function rasterise(svg: string, size: number): Promise<ImageData> {
  return new Promise((resolve, reject) => {
    const img = new Image(size, size);
    img.onload = () => {
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = size;
      const ctx = canvas.getContext('2d')!;
      ctx.drawImage(img, 0, 0, size, size);
      resolve(ctx.getImageData(0, 0, size, size));
    };
    img.onerror = reject;
    const sized = svg.replace('<svg ', `<svg width="${size}" height="${size}" color="#111111" `).replace(/currentColor/g, '#111111');
    img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(sized)}`;
  });
}

/** Finding highlight ring (72 px): a tinted disc with a solid rim, drawn around a device symbol. */
function ringImage([r, g, b]: readonly [number, number, number]): { width: number; height: number; data: Uint8ClampedArray } {
  const size = 72;
  const data = new Uint8ClampedArray(size * size * 4);
  const c = (size - 1) / 2;
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const d = Math.hypot(x - c, y - c);
      const a = d > 35 ? 0 : d > 30 ? 255 : 60; // rim 5 px, inside tinted
      const o = (y * size + x) * 4;
      data[o] = r;
      data[o + 1] = g;
      data[o + 2] = b;
      data[o + 3] = a;
    }
  }
  return { width: size, height: size, data };
}
