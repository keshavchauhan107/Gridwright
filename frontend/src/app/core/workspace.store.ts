import { Injectable,
  Injector, computed, inject, signal } from '@angular/core';
import { Subject, firstValueFrom, timeout } from 'rxjs';

import { ApiService } from './api.service';
import { FindingsState } from './findings-state';
import { GeometryCache } from './geometry-cache';
import { FeatureCollection, Finding, Meta, StudyTable, TreeNode, UiAction, UiPanel, View } from './models';
import { StudyState, StudyView, levelFor, runOf } from './study-state';
import { TOOLS, ToolDef } from './symbols';

export type MapCommand =
  | { kind: 'fit'; bbox: [number, number, number, number] }
  | { kind: 'fly'; lonlat: [number, number]; zoom?: number }
  /** Be there at once: the camera the 3D view hands back when it closes. */
  | { kind: 'look'; center: [number, number]; zoom: number }
  /** Open the clearance check beside the 3D view. */
  | { kind: 'clearances' }
  /** Outline and frame elements. `quiet` leaves the drawer as it is; the diagram opens the properties otherwise. */
  | { kind: 'highlight'; ids: string[]; severity?: 'error' | 'warning' | 'info'; quiet?: boolean }
  /** One zoom step in (+1) or out (-1), or an absolute level (map zoom; a percentage in the Schematic view). */
  | { kind: 'zoom'; step?: 1 | -1; level?: number }
  /** Drop the selection and highlights on the map and in the single-line diagram. */
  | { kind: 'clear_selection' };

/** The map camera as the map view reports it (for the screen context). */
export interface MapViewport {
  center: [number, number];
  zoom: number;
  bbox: [number, number, number, number];
}

/** What was said about a drawing that the camera is to photograph for the import. */
export type Drawing = Pick<UiAction, 'name' | 'substation' | 'voltage_kv'>;

/** The camera while it is on, for the voice agent and the import (features/camera, docs/voice-agent.md §11). */
export interface Lens {
  /** What it shows now or, with `until`, showed in the seconds before that, as a JPEG data URL; null: no picture. */
  picture(until?: number): Promise<string | null>;
  /** This picture goes to the AI model now: the panel shows it, with the time. */
  sent(image: string): void;
  /** Photograph the drawing in front of it and import it; the review opens. */
  read(drawing: Drawing): Promise<void>;
}

/** How long a camera may take to start; the browser may have to ask for permission first. */
export const CAMERA_WAIT_MS = 20_000;

/** UI actions that only change what is shown, or refresh what they changed themselves (`network_changed`). */
const VIEW_ONLY_ACTIONS = new Set<UiAction['type']>([
  'set_view', 'zoom', 'open_panel', 'close_panel', 'clear_selection', 'clear_route',
  'select_elements', 'zoom_to_element', 'open_properties', 'network_changed', 'read_sketch',
]);

/**
 * The device an element ref names (`<type>:<id>`, as validation findings and the voice agent name elements), or null
 * for a node or a section, which have no properties panel of their own.
 */
export function deviceOfRef(ref: string): { type: string; id: string } | null {
  const cut = ref.indexOf(':');
  if (cut <= 0 || cut === ref.length - 1) return null;
  const type = ref.slice(0, cut);
  return type === 'node' || type === 'section' ? null : { type, id: ref.slice(cut + 1) };
}

const NETWORK_TIMEOUT_MS = 30_000;
/** A study that is run again is asked after this often, and at most this many times (ten minutes). */
const RERUN_POLL_MS = 2_000;
const RERUN_POLLS = 300;

export interface Toast {
  text: string;
  tone: 'info' | 'error' | 'success';
}

/** Application state shared by the toolbar, the map and the chat (signals). */
/** Tabs of the left drawer: the network hierarchy, the SLD editor's symbol library, and properties. */
export type DrawerTab = 'hierarchy' | 'library' | 'properties';

@Injectable({ providedIn: 'root' })
export class WorkspaceStore {
  private readonly api = inject(ApiService);

  readonly meta = signal<Meta | null>(null);
  readonly tree = signal<TreeNode[]>([]);
  readonly treeState = signal<'loading' | 'ready' | 'empty' | 'stale' | 'failed'>('loading');
  readonly treeUpdatedAt = signal<Date | null>(null);
  private treeRequest = 0;
  private overviewRequest = 0;
  readonly overviewError = signal(false);
  readonly gridOverviewError = signal(false);
  readonly view = signal<View>('geo');
  /** The map is shown in 3D: the same view (`geo`), feeders and selection, drawn by `features/scene3d`. */
  readonly threeD = signal(false);
  private readonly activeCode = signal<string | null>(null);
  readonly activeFeeder = this.activeCode.asReadonly();
  readonly activeGeojson = signal<FeatureCollection | null>(null);
  readonly overview = signal<FeatureCollection | null>(null);
  /** High-voltage lines, power transformers and substations around the feeders (map context). */
  readonly gridOverview = signal<FeatureCollection | null>(null);
  /**
   * What each view draws, configured in the Network hierarchy panel: feeders ticked for the map and for the
   * single-line diagram. A feeder can only be ticked for a view that can draw it (``canShow``).
   */
  readonly mapSelection = signal<Set<string>>(new Set());
  readonly sldSelection = signal<Set<string>>(new Set());
  readonly selection = computed(() => (this.view() === 'geo' ? this.mapSelection() : this.sldSelection()));
  /** Devices and sections of the other ticked map feeders (the active one is ``activeGeojson``). */
  readonly mapDetails = signal<FeatureCollection | null>(null);
  readonly chatCollapsed = signal(readFlag(CHAT_KEY));
  /** The left drawer (Network hierarchy | Properties), collapsed to an edge tab like the chat. */
  readonly drawerCollapsed = signal(readFlag(DRAWER_KEY));
  /** The search box (top left of the map/schematic) is open: the left edge chips move down to stay clear of it. */
  readonly searchOpen = signal(false);
  readonly drawerTab = signal<DrawerTab>('hierarchy');
  /** The SLD editor's injector while the Schematic view shows one: the drawer renders the editor's library and
   *  properties panels with it (they read the editor's store and context). */
  readonly sldEditorInjector = signal<Injector | null>(null);
  /** Something is selected in the SLD editor (the drawer shows a hint otherwise). */
  readonly sldHasSelection = signal(false);
  /** Properties tab shows the full device sheet (type swap, loads, remove) instead of the editor's panel. */
  readonly fullDeviceSheet = signal(false);
  /** Map toolbar: Pan mode (clicks select nothing) and Place mode (the Library in the drawer picks the tool). */
  readonly mapPan = signal(false);
  readonly mapPlacing = signal(false);
  /** The SLD editor's Place tool is on (its library is in use). */
  readonly sldPlacing = signal(false);
  /** The strip of open single-line diagrams (left "SLDs" chip) is shown. */
  readonly sldStripOpen = signal(false);
  /** A substation without a position waits for a click on the map (the assistant could not locate it). */
  readonly placingSubstation = signal<{ code: string; name: string } | null>(null);
  /** The bottom toolbar (map and SLD) folded into a "Tools" chip. */
  readonly toolbarCollapsed = signal(readFlag(TOOLBAR_KEY));
  /** Something is being placed (map Place / a map tool, or the SLD editor's Place): the Library chip and tab show. */
  readonly placingNow = computed(() => (this.view() === 'geo' ? this.mapPlacing() || !!this.activeTool() : this.sldPlacing()));
  /** Something is selected (a map device, or anything in the SLD): the Properties chip and tab show. */
  readonly selectingNow = computed(() => (this.view() === 'geo' ? !!this.selected() : this.sldHasSelection() || !!this.selected()));
  /** Drawer width in px, stretched by dragging its right edge (min 280, max 60 % of the window). */
  readonly drawerWidth = signal(readNumber(DRAWER_WIDTH_KEY, 340));
  private readonly reports = new FindingsState();
  readonly findings = this.reports.list;
  readonly findingsSource = this.reports.source;
  readonly findingsMinimised = this.reports.minimised;
  private reportToast: Toast | null = null;
  /** What is selected in the single-line diagram, as network refs (`type` + `id`), for the screen context. */
  readonly sldSelected = signal<{ type: string; id: string }[]>([]);
  /** The last Gridwright Study of the network as it is now whose overlay was drawn (kept after it is cleared). */
  readonly lastStudyId = signal<string | null>(null);
  /** Bumped when the map stops moving (the screen context's map camera changed). */
  readonly mapMoves = signal(0);
  /** Reads the map camera; set by the map view while its MapLibre map exists. */
  mapViewport: (() => MapViewport | null) | null = null;
  /**
   * Draws what a view shows now, `px` pixels on its longer side (null: not ready yet), for the voice agent to look at.
   * Set by the map and the diagram while they are there.
   */
  readonly pictures: Partial<Record<View, (px: number) => Promise<HTMLCanvasElement | null>>> = {};
  /**
   * The camera the user shows things with; its panel is there while it is on. Null: this computer has none, or the server
   * does not allow it (VoiceService). `starting`: no picture yet, the browser may be asking for permission.
   */
  readonly camera = signal<'off' | 'starting' | 'on' | null>(null);
  /** Set by the camera panel while the camera is on. */
  lens: Lens | null = null;
  /** The "What can I say?" list, above the composer. */
  readonly voiceHelpOpen = signal(false);
  /** The Gridwright Study drawn over the active feeder: the current result, or an earlier one opened over it. */
  readonly study = new StudyState();
  readonly studyOverlay = computed(() => this.study.shown()?.overlay ?? null);
  readonly route = signal<[number, number][] | null>(null);
  readonly activeTool = signal<ToolDef | null>(null);
  readonly toast = signal<Toast | null>(null);
  readonly equipmentChoice = signal<Record<string, string>>(readChoices());
  readonly loading = signal(false);
  readonly overviewLoading = signal(false);
  /** Hand-drawn SLD being reviewed (sketch job id); the review panel covers the map while set. */
  readonly sketchJob = signal<string | null>(null);
  readonly sketchUploadOpen = signal(false);
  /** Sketch job to build without review once read ("Build automatically" on upload). */
  readonly sketchAutoBuild = signal<string | null>(null);
  /** Device whose properties panel is open (type + id on the active feeder). */
  readonly selected = signal<{ type: string; id: string } | null>(null);
  /** `selected` was set by voice while drawing or zooming: the properties do not open by themselves (app.ts). */
  selectedQuietly: { type: string; id: string } | null = null;
  /** Elements to outline that were named while the diagram editor was still loading; it takes them when it is there. */
  outlineWaiting: { ids: string[]; quiet?: true } | null = null;
  /** What the SLD view reports for the footer: the feeder being edited and its save state (null outside it). */
  readonly sldStatus = signal<{ feeder: string | null; state: 'saved' | 'pending' | 'saving' | 'error'; label: string } | null>(null);
  /**
   * In the Schematic view the SLD inspector shows the selected device's equipment properties; the full
   * properties sheet (loads, attributes, type, removal) opens on request ("All properties…").
   */
  /** Bumped when the active feeder's network changed: the single-line diagram (Schematic view) reloads. */
  readonly sldVersion = signal(0);
  /**
   * Bumped whenever the active feeder's network changed (commands, undo, a diagram save that changed the
   * network): what shows network data (the properties panels) reloads. Unlike `sldVersion` it does not
   * redraw the single-line diagram.
   */
  readonly networkVersion = signal(0);
  readonly mapCommands = new Subject<MapCommand>();
  /** Feeder to bring into view on the SLD canvas (several diagrams can share it). */
  readonly sldFocus = new Subject<string>();

  readonly feeders = computed(() => flatten(this.tree()).filter((n) => n.level === 'feeder'));
  readonly substations = computed(() => flatten(this.tree()).filter((n) => n.level === 'substation'));
  readonly visibleLayerCount = computed(() => this.selection().size);
  readonly activeFeederNode = computed(() => this.feeders().find((f) => f.code === this.activeFeeder()) ?? null);

  async init(): Promise<void> {
    await Promise.all([this.loadMeta(), this.refreshTree()]);
  }

  private async loadMeta(): Promise<void> {
    try {
      this.meta.set(await firstValueFrom(this.api.meta().pipe(timeout(NETWORK_TIMEOUT_MS))));
    } catch {
      this.notify('Could not load workspace settings.', 'error');
    }
  }

  async refreshTree(): Promise<void> {
    const request = ++this.treeRequest;
    if (this.treeState() === 'failed' && !this.meta()) void this.loadMeta();
    this.treeState.set('loading');
    let tree: TreeNode[];
    try {
      tree = await firstValueFrom(this.api.tree().pipe(timeout(NETWORK_TIMEOUT_MS)));
      if (!Array.isArray(tree)) throw new Error('Invalid hierarchy response');
    } catch {
      if (request === this.treeRequest) this.treeState.set(this.treeUpdatedAt() ? 'stale' : 'failed');
      return;
    }
    if (request !== this.treeRequest) return;
    this.geometry.clear();
    this.tree.set(tree);
    this.treeUpdatedAt.set(new Date());
    this.treeState.set(this.feeders().length ? 'ready' : 'empty');
    this.restoreSelection();
    if (this.activeFeeder() && !this.activeFeederNode()) this.clearActive();
    void this.syncMapDetails();
    await this.loadOverview();
  }

  /** The feeder and grid layers can fail independently of each other and of the hierarchy. */
  async loadOverview(failedOnly = false): Promise<void> {
    const request = ++this.overviewRequest;
    this.overviewLoading.set(true);
    const load = async (grid: boolean) => {
      const layer = grid ? this.gridOverview : this.overview;
      const failed = grid ? this.gridOverviewError : this.overviewError;
      if (failedOnly && !failed()) return;
      try {
        const response = grid ? this.api.gridOverview() : this.api.overview();
        const data = await firstValueFrom(response.pipe(timeout(NETWORK_TIMEOUT_MS)));
        if (request !== this.overviewRequest) return;
        layer.set(data);
        failed.set(false);
      } catch {
        if (request !== this.overviewRequest) return;
        layer.set(null);
        failed.set(true);
      }
    };
    await Promise.all([load(false), load(true)]);
    if (request === this.overviewRequest) this.overviewLoading.set(false);
  }

  /**
   * Show one feeder. The map (EPSG:4326) and the single-line diagram (SLD-GRID) are different documents in
   * different coordinate systems: the map view loads the feeder's GeoJSON, the Schematic view draws its SLD
   * document (SldViewComponent loads it when the active feeder or ``sldVersion`` changes).
   */
  /** A feeder just created (e.g. from an imported drawing): refresh the hierarchy, tick only it for the SLD view
   *  (every other SLD feeder unticked) and open its single-line diagram. */
  async openOnlyOnSld(code: string): Promise<void> {
    await this.refreshTree();
    this.sldSelection.set(new Set([code]));
    this.saveSelection();
    await this.focusFeeder(code, 'schematic', true, true);
  }

  /** Rename a feeder (its code stays); the hierarchy reloads. */
  async renameFeeder(code: string, name: string): Promise<boolean> {
    const clean = name.trim();
    if (!clean) return false;
    try {
      await firstValueFrom(this.api.renameFeeder(code, clean));
      await this.refreshTree();
      this.notify(`Feeder renamed to ${clean}`, 'success');
      return true;
    } catch (err: any) {
      this.notify(err?.error?.detail ?? 'The feeder could not be renamed', 'error');
      return false;
    }
  }

  async focusFeeder(code: string, view?: View, fit = true, fresh = false): Promise<void> {
    const target = this.viewFor(code, view ?? this.view(), !!view);
    this.view.set(target);
    this.addToSelection(target, code);
    if (this.activeFeeder() !== code) this.selected.set(null);
    if (target === 'schematic') {
      this.activeGeojson.set(null);
      this.setActiveFeeder(code);
      if (fresh) this.sldVersion.update((v) => v + 1);
      if (fit) this.sldFocus.next(code);
      return;
    }
    void this.syncMapDetails(code);
    if (this.activeFeeder() !== code || this.activeGeojson()?.properties['view'] !== target) this.activeGeojson.set(null);
    this.setActiveFeeder(code);
    if (fresh) this.geometry.forget(code, target);
    const request = ++this.focusRequest;
    this.loading.set(true);
    try {
      const fc = await this.geometry.get(code, target);
      if (request !== this.focusRequest) return; // a later click or view switch won
      this.activeGeojson.set(fc);
      if (fit && fc.bbox) this.mapCommands.next({ kind: 'fit', bbox: fc.bbox });
      if (!fc.bbox && target === 'geo') this.notify(`${code} has no map coordinates; showing schematic`, 'info');
      else if (!fc.bbox) this.notify(`${code} has no sections to draw yet`, 'info');
    } catch {
      if (request === this.focusRequest) this.notify(`Could not load feeder ${code}`, 'error');
    } finally {
      if (request === this.focusRequest) this.loading.set(false);
    }
  }

  /**
   * Switch Map / Schematic. The active feeder stays active when the new view can draw it; otherwise
   * ``fallbackFeeder`` (e.g. the one in view) is shown, else just the feeders ticked for that view.
   */
  async setView(view: View, fallbackFeeder?: string | null, threeD = false): Promise<void> {
    const turned = view === 'geo' && this.view() === 'geo' && this.threeD() !== threeD;
    this.view.set(view);
    this.threeD.set(threeD && view === 'geo');
    if (threeD) this.selectTool(null); // nothing is drawn or placed in 3D
    if (turned) return; // the same data and place, from another angle
    const active = this.activeFeeder();
    if (active && !this.canShow(active, view)) this.clearActive();
    const code = this.activeFeeder() ?? fallbackFeeder ?? null;
    if (code && this.canShow(code, view)) await this.focusFeeder(code, view, !threeD); // 3D opens in the street
    else if (view === 'schematic' && !this.sldSelection().size) this.notify('Tick feeders in the Network hierarchy to draw their single-line diagrams', 'info');
    else if (view === 'geo') void this.syncMapDetails();
  }

  /** The 3D view, if this installation has one. */
  private async enter3d(feeder: string | null): Promise<void> {
    if (!this.meta()?.scenes) this.notify('The 3D view is not available: Gridwright 3D is not connected', 'info');
    else if (!this.threeD()) await this.setView('geo', feeder, true);
  }

  // ------------------------------------------------------------------ what each view draws
  /** Whether a view can draw a feeder: the map needs coordinates, an SLD needs a network (backend ``feeder_views``). */
  canShow(code: string, view: View): boolean {
    const f = this.feeders().find((n) => n.code === code);
    if (!f) return true; // just created, the tree is not refreshed yet
    return view === 'geo' ? (f.has_map ?? f.mode !== 'schematic') : (f.has_sld ?? true);
  }

  /** Tick or untick feeders for a view; feeders the view cannot draw are skipped. Returns the codes changed. */
  setSelected(view: View, codes: string[], on: boolean): string[] {
    const target = view === 'geo' ? this.mapSelection : this.sldSelection;
    const next = new Set(target());
    const changed = codes.filter((c) => this.canShow(c, view) && next.has(c) !== on);
    for (const c of changed) {
      if (on) next.add(c);
      else next.delete(c);
    }
    if (!changed.length) return changed;
    target.set(next);
    this.saveSelection();
    const active = this.activeFeeder();
    if (!on && view === this.view() && active && changed.includes(active)) this.clearActive();
    if (view === 'geo') void this.syncMapDetails();
    return changed;
  }

  toggleFeeder(code: string): void {
    this.setSelected(this.view(), [code], !this.selection().has(code));
  }

  /** Zoom the map to feeders (their overview lines). */
  fitFeeders(codes: string[]): void {
    const wanted = new Set(codes);
    const xs: number[] = [];
    const ys: number[] = [];
    for (const f of this.overview()?.features ?? []) {
      if (!wanted.has(f.properties['feeder'])) continue;
      const points = (f.geometry.type === 'Point' ? [f.geometry.coordinates] : f.geometry.coordinates) as number[][];
      for (const [x, y] of points) {
        xs.push(x);
        ys.push(y);
      }
    }
    if (xs.length) this.mapCommands.next({ kind: 'fit', bbox: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] });
  }

  private addToSelection(view: View, code: string): void {
    const target = view === 'geo' ? this.mapSelection : this.sldSelection;
    if (target().has(code)) return;
    target.set(new Set([...target(), code]));
    this.saveSelection();
  }

  /** The view to show a feeder in: the wanted one if it can draw the feeder, else the other (with a note). */
  private viewFor(code: string, wanted: View, explicit: boolean): View {
    if (this.canShow(code, wanted)) return wanted;
    const other: View = wanted === 'geo' ? 'schematic' : 'geo';
    if (!this.canShow(code, other)) return wanted;
    if (explicit || wanted === 'geo') {
      const name = this.feeders().find((f) => f.code === code)?.name ?? code;
      this.notify(wanted === 'geo' ? `${name} has no map coordinates; showing its SLD` : `${name} has no network to draw yet; showing the map`, 'info');
    }
    return other;
  }

  /** SLD tabs can change the active feeder without going through focusFeeder. */
  setActiveFeeder(code: string | null): void {
    if (code === this.activeFeeder()) return;
    this.invalidateReports();
    this.activeCode.set(code);
  }

  private clearActive(): void {
    this.setActiveFeeder(null);
    this.activeGeojson.set(null);
    this.selected.set(null);
  }

  /** Load the devices of the ticked map feeders (all but the active one), unless too many are ticked. */
  async syncMapDetails(active: string | null = this.activeFeeder()): Promise<void> {
    const codes = [...this.mapSelection()].filter((c) => c !== active);
    const request = ++this.detailRequest;
    if (!codes.length || codes.length > MAP_DETAIL_LIMIT) {
      this.mapDetails.set(null);
      if (codes.length > MAP_DETAIL_LIMIT && !this.detailNoted) {
        this.detailNoted = true;
        this.notify(`${codes.length + 1} feeders ticked: showing their lines; devices appear for up to ${MAP_DETAIL_LIMIT} feeders`, 'info');
      }
      return;
    }
    this.detailNoted = false;
    const collections = await inTurns(codes, DETAILS_AT_ONCE, async (code) => {
      if (request !== this.detailRequest) return null; // a later call has taken over
      try {
        return { code, fc: await this.geometry.get(code, 'geo') };
      } catch {
        return null;
      }
    });
    if (request !== this.detailRequest) return;
    const features = collections.flatMap((c) =>
      c ? c.fc.features.map((f) => ({ ...f, properties: { ...f.properties, feeder: c.code } })) : []);
    this.mapDetails.set({ type: 'FeatureCollection', features, bbox: null, properties: {} });
  }

  private restoreSelection(): void {
    // On refresh the live selection is authoritative, even when browser storage is unavailable.
    const stored = this.selectionRestored
      ? { map: [...this.mapSelection()], sld: [...this.sldSelection()] }
      : readSelection();
    const pick = (view: View, codes: string[]) => new Set(codes.filter((c) => this.feeders().some((f) => f.code === c) && this.canShow(c, view)));
    if (stored) {
      this.mapSelection.set(pick('geo', stored.map));
      this.sldSelection.set(pick('schematic', stored.sld));
    } else if (!this.selectionRestored) {
      // first visit: the map shows every georeferenced feeder (as before), the SLD view waits for a pick
      this.mapSelection.set(new Set(this.feeders().filter((f) => this.canShow(f.code, 'geo')).map((f) => f.code)));
    }
    this.selectionRestored = true;
  }

  private saveSelection(): void {
    try {
      localStorage.setItem(SELECTION_KEY, JSON.stringify({ map: [...this.mapSelection()], sld: [...this.sldSelection()] }));
    } catch { /* storage unavailable */ }
  }

  toggleToolbar(): void {
    this.toolbarCollapsed.set(!this.toolbarCollapsed());
    try {
      localStorage.setItem(TOOLBAR_KEY, this.toolbarCollapsed() ? '1' : '0');
    } catch { /* storage unavailable */ }
  }

  private readonly beforeFocus = signal<{ drawer: boolean; chat: boolean } | null>(null);
  readonly focusMode = computed(() => this.beforeFocus() !== null);
  private readonly desktopPanels = signal<{ drawer: boolean; chat: boolean } | null>(null);
  readonly compact = computed(() => this.desktopPanels() !== null);
  readonly panelOpen = computed(() => this.compact() && (!this.drawerCollapsed() || !this.chatCollapsed()));

  /** Reserve 450px for the canvas alongside the default 340px drawer and 470px chat. */
  layoutPanels(width: number): void {
    const desktop = this.desktopPanels();
    if (width < 1260 && !desktop) {
      this.desktopPanels.set({ drawer: this.drawerCollapsed(), chat: this.chatCollapsed() });
      this.showCanvas();
    } else if (width >= 1260 && desktop) {
      this.drawerCollapsed.set(desktop.drawer);
      this.chatCollapsed.set(desktop.chat);
      this.desktopPanels.set(null);
    }
  }

  showCanvas(): void {
    if (!this.compact()) return;
    this.drawerCollapsed.set(true);
    this.chatCollapsed.set(true);
  }

  /** Collapse both panels temporarily, keeping their usual state in local storage. */
  toggleFocusMode(): void {
    const previous = this.beforeFocus();
    this.beforeFocus.set(previous ? null : { drawer: this.drawerCollapsed(), chat: this.chatCollapsed() });
    this.drawerCollapsed.set(previous?.drawer ?? true);
    this.chatCollapsed.set(previous?.chat ?? true);
  }

  toggleDrawer(): void {
    this.drawerCollapsed.set(!this.drawerCollapsed());
    if (this.compact()) {
      this.chatCollapsed.set(true);
      return;
    }
    if (this.focusMode()) return;
    try {
      localStorage.setItem(DRAWER_KEY, this.drawerCollapsed() ? '1' : '0');
    } catch { /* storage unavailable */ }
  }

  /** Show the drawer on a tab (expanding it when collapsed). */
  openDrawer(tab: DrawerTab): void {
    this.drawerTab.set(tab);
    if (this.drawerCollapsed()) this.toggleDrawer();
  }

  setDrawerWidth(px: number): void {
    const width = typeof window === 'undefined' ? 1600 : window.innerWidth;
    const max = Math.max(DRAWER_MIN_PX, Math.min(DRAWER_MAX_PX, width - 450 - (this.chatCollapsed() ? 0 : 470)));
    this.drawerWidth.set(Math.round(Math.min(Math.max(px, DRAWER_MIN_PX), max)));
  }

  saveDrawerWidth(): void {
    try {
      localStorage.setItem(DRAWER_WIDTH_KEY, String(this.drawerWidth()));
    } catch { /* storage unavailable */ }
  }

  toggleChat(): void {
    this.chatCollapsed.set(!this.chatCollapsed());
    if (this.compact()) {
      this.drawerCollapsed.set(true);
      return;
    }
    if (this.focusMode()) return;
    try {
      localStorage.setItem(CHAT_KEY, this.chatCollapsed() ? '1' : '0');
    } catch { /* storage unavailable */ }
  }

  private readonly geometry = new GeometryCache((code, view) => firstValueFrom(this.api.geojson(code, view)), MAP_DETAIL_LIMIT + 8);
  private focusRequest = 0;
  private detailRequest = 0;
  private detailNoted = false;
  /** Counts the lists of actions, and the last one whose voice edit is shown: a slow one does not come back over it. */
  private actionLists = 0;
  private changeShown = 0;
  private selectionRestored = false;

  /**
   * A diagram save changed the network of `code` (docs/sld-document.md §5). The SLD view already holds the
   * re-rendered diagram, so only the map data and the properties are refreshed: no `sldVersion` bump, which
   * would make the SLD view reload the document it just received.
   */
  networkChanged(code: string): void {
    if (code === this.activeFeeder()) this.invalidateReports();
    this.geometry.forget(code);
    this.networkVersion.update((v) => v + 1);
  }

  async reloadActive(): Promise<void> {
    this.invalidateReports();
    this.networkVersion.update((v) => v + 1);
    const code = this.activeFeeder();
    if (code) await this.focusFeeder(code, this.view(), false, true);
    else this.sldVersion.update((v) => v + 1);
  }

  selectTool(tool: ToolDef | null): void {
    if (tool && tool.behaviour !== 'substation' && !this.activeFeeder()) {
      this.notify('Select or create a feeder first (ask the assistant or pick one from the layers panel).', 'info');
    }
    this.activeTool.set(this.activeTool()?.id === tool?.id ? null : tool);
  }

  /** Equipment the tool will place: the planner's choice for this tool, else the utility's typical item. */
  equipmentFor(tool: ToolDef): string | undefined {
    return this.equipmentChoice()[tool.id] ?? (tool.equipmentRole ? this.meta()?.typical_equipment?.[tool.equipmentRole] : undefined);
  }

  setEquipment(tool: ToolDef, equipmentId: string, persist = true): void {
    const next = { ...this.equipmentChoice(), [tool.id]: equipmentId };
    this.equipmentChoice.set(next);
    if (!persist) return;
    try {
      localStorage.setItem(EQUIPMENT_KEY, JSON.stringify(next));
    } catch { /* storage unavailable */ }
  }

  async applyCommands(commands: Record<string, unknown>[], summary: string): Promise<boolean> {
    const code = this.activeFeeder();
    if (!code) return false;
    try {
      await firstValueFrom(this.api.commands(code, commands, summary));
      await this.reloadActive();
      this.notify(summary, 'success');
      return true;
    } catch (err: any) {
      this.notify(err?.error?.detail ?? 'The edit was rejected', 'error');
      return false;
    }
  }

  async undo(): Promise<void> {
    const code = this.activeFeeder();
    if (!code) return;
    try {
      await firstValueFrom(this.api.undo(code));
      await this.reloadActive();
      this.notify('Undone', 'success');
    } catch (err: any) {
      this.notify(err?.error?.detail ?? 'Nothing to undo', 'info');
    }
  }

  private invalidateReports(): void {
    this.clearStudyOverlay();
    this.clearFindings();
  }

  clearFindings(): void {
    this.reports.clear();
    if (this.reportToast && this.toast() === this.reportToast) this.toast.set(null);
    this.reportToast = null;
  }

  async validateActive(): Promise<void> {
    const code = this.activeFeeder();
    if (!code) return;
    const ticket = this.reports.ticket();
    try {
      const report = await firstValueFrom(this.api.validate(code));
      if (code !== this.activeFeeder() || !this.reports.publish(ticket, 'Validation', report.findings)) return;
      this.notify(`${code}: ${report.counts['error']} errors, ${report.counts['warning']} warnings`, 'info');
    } catch {
      if (!this.reports.isOpen(ticket) || code !== this.activeFeeder()) return;
      this.notify(`Could not validate ${code}. Try again.`, 'error');
    }
    this.reportToast = this.toast();
  }

  /**
   * Draw a Gridwright Study overlay on the map: open the feeder, colour it, list the violations, fly to the worst point.
   * A result of an earlier network is shown as one: the current result and the findings stay as they are.
   */
  async showStudyOverlay(studyId: string, name: string | null, level: number | null, feeder?: string, lonlat?: [number, number] | null): Promise<void> {
    const request = this.study.begin();
    let ticket = this.reports.ticket();
    try {
      const result = await firstValueFrom(this.api.study(studyId));
      if (!this.study.isLatest(request)) return;
      const overlay = name ?? result['primary_overlay'] ?? 'voltage';
      const feeders: string[] = result['feeders'] ?? [result['feeder']]; // several: the feeders of a substation together
      const active = this.activeFeeder();
      const code = feeder ?? (active && feeders.includes(active) ? active : feeders[0]);
      if (code && (active !== code || this.view() !== 'geo')) {
        // focusFeeder selects synchronously, then awaits geometry. Retain only our own switch.
        const focusing = this.focusFeeder(code, 'geo', !lonlat);
        this.study.keep(request);
        ticket = this.reports.ticket();
        await focusing;
        if (!this.study.isLatest(request) || this.activeFeeder() !== code) return;
      }
      const levelsOf = result['overlay_levels_by_name'] ?? {};
      const data = await firstValueFrom(this.api.studyOverlay(studyId, overlay, levelFor(levelsOf, overlay, level)));
      if (!this.study.isLatest(request)) return;
      if (!feeders.includes(code)) {
        this.notify('This study belongs to a different feeder.', 'error');
        return;
      }
      const current = this.study.show({
        overlay: { ...data, feeder: code }, run: runOf({ ...result, study_id: studyId }),
        names: Object.keys(result['overlays'] ?? {}).sort(), levels: result['overlay_levels'] ?? [], levelsOf,
        table: (result['table'] as StudyTable | undefined) ?? null,
      });
      if (!this.study.current()) this.reports.drop('Study'); // those of a result that is no longer the current one
      if (current) {
        this.lastStudyId.set(studyId);
        this.reports.publish(ticket, 'Study', (('delta' in result) ? result['violations_new'] : result['violations']) ?? []);
      }
      if (lonlat) this.mapCommands.next({ kind: 'fly', lonlat, zoom: 16 });
    } catch {
      if (this.study.isLatest(request)) this.notify('The study result could not be loaded (is the Gridwright Study service running?)', 'error');
    }
  }

  /** Another overlay or load level of the study on the map. Its result is known, so only the overlay is asked for. */
  async switchStudyOverlay(name: string, level: number | null | undefined): Promise<void> {
    const view = this.study.shown();
    if (!view) return;
    const request = this.study.begin();
    try {
      const data = await firstValueFrom(this.api.studyOverlay(view.run.study_id, name, levelFor(view.levelsOf, name, level)));
      if (this.study.isLatest(request)) this.study.show({ ...view, overlay: { ...data, feeder: view.overlay.feeder } });
    } catch {
      if (this.study.isLatest(request)) this.notify('The study result could not be loaded (is the Gridwright Study service running?)', 'error');
    }
  }

  /** Run a study again on the network as it is now. It becomes the current result; the one it repeats is kept. */
  async rerunStudy(studyId: string): Promise<void> {
    if (this.study.rerunning()) return;
    const feeder = this.activeFeeder();
    const shown = this.studyOverlay();
    this.study.rerunning.set(studyId);
    try {
      let result = await firstValueFrom(this.api.rerunStudy(studyId));
      for (let i = 0; i < RERUN_POLLS && ['queued', 'running'].includes(result['status']); i++) {
        await new Promise((done) => setTimeout(done, RERUN_POLL_MS));
        result = await firstValueFrom(this.api.study(result['study_id']));
      }
      if (result['status'] !== 'done') {
        this.notify(result['status'] === 'failed'
          ? `The study cannot be run on the network as it is now: ${result['error'] ?? 'it failed'}`
          : 'The study is still running. It will be in the list of runs of this feeder when it has finished.', 'error');
      } else if (this.activeFeeder() !== feeder) {
        this.notify(`The study of ${feeder} has finished. It is in the list of runs of that feeder.`, 'info');
      } else {
        const name = shown && shown.name in (result['overlays'] ?? {}) ? shown.name : null;
        await this.showStudyOverlay(result['study_id'], name, shown?.level ?? null, feeder ?? undefined);
      }
    } catch (err: any) {
      this.notify(err?.error?.detail ?? 'The study could not be run again (is the Gridwright Study service running?)', 'error');
    } finally {
      this.study.rerunning.set(null);
    }
  }

  /** The × of the legend: an earlier result gives way to the current one; the current one goes with its findings. */
  closeStudy(): void {
    const current = this.study.current();
    if (!this.study.earlier()) this.clearStudyOverlay();
    else {
      this.study.closeEarlier();
      if (current) void this.checkStudy(current);
    }
  }

  /** The network may have been edited elsewhere since the current result was opened: then it is an earlier one too. */
  private async checkStudy(view: StudyView): Promise<void> {
    const request = this.study.begin();
    try {
      const run = runOf(await firstValueFrom(this.api.study(view.run.study_id)));
      if (this.study.isLatest(request) && !this.study.show({ ...view, run })) this.reports.drop('Study');
    } catch { /* it stays as it was */ }
  }

  clearStudyOverlay(): void {
    this.study.clear();
    this.reports.drop('Study');
  }

  /** A study table row: fly to its element and outline it. */
  showStudyRow(row: { ref?: string | null; lonlat?: [number, number] | null }): void {
    if (row.lonlat) this.mapCommands.next({ kind: 'fly', lonlat: row.lonlat, zoom: 17 });
    if (row.ref) this.mapCommands.next({ kind: 'highlight', ids: [row.ref], severity: 'warning' });
  }

  /** Execute UI actions sent by the agents. */
  async applyActions(actions: UiAction[]): Promise<void> {
    const list = ++this.actionLists;
    // view-only actions (voice: views, panels, zoom) leave the data alone; anything else may follow an agent's edit
    const refresh = actions.some((a) => !VIEW_ONLY_ACTIONS.has(a.type));
    if (refresh) {
      this.geometry.clear(); // the agent may have edited feeders before acting
      this.sldVersion.update((v) => v + 1);
    }
    for (const action of actions) {
      switch (action.type) {
        case 'refresh_hierarchy':
          // Agent edits can replace network data without an explicit network_changed action.
          this.invalidateReports();
          await this.refreshTree();
          break;
        case 'focus_feeder':
          if (!action.feeder) break;
          if (action.view === 'geo') this.threeD.set(false); // the map was asked for by name
          await this.focusFeeder(action.feeder, action.view === '3d' ? 'geo' : action.view, action.view !== '3d' || this.threeD());
          if (action.view === '3d') await this.enter3d(action.feeder);
          break;
        case 'fly_to':
          if (action.lonlat) this.mapCommands.next({ kind: 'fly', lonlat: action.lonlat, zoom: typeof action.zoom === 'number' ? action.zoom : undefined });
          break;
        case 'set_view':
          if (action.view === 'geo' || action.view === 'schematic') await this.setView(action.view);
          else if (action.view === '3d') await this.enter3d(null);
          break;
        case 'zoom':
          this.zoom(action.zoom ?? 'in');
          break;
        case 'open_panel':
          if (action.panel && action.panel !== 'all') this.openPanel(action.panel);
          break;
        case 'close_panel':
          if (action.panel) this.closePanel(action.panel);
          break;
        case 'clear_selection':
          this.clearSelection();
          break;
        case 'select_elements':
          this.selectElements(action.ids ?? []);
          break;
        case 'zoom_to_element':
          if (action.id) this.pointAt([action.id]);
          break;
        case 'network_changed':
          await this.showChange(action.feeder ?? this.activeFeeder(), action.ids ?? [], list);
          break;
        case 'open_properties':
          if (action.id) this.openProperties(action.id);
          break;
        case 'read_sketch':
          void this.readSketch({ name: action.name, substation: action.substation, voltage_kv: action.voltage_kv });
          break;
        case 'clear_route':
          this.route.set(null);
          break;
        case 'show_route':
          this.route.set(action.coordinates ?? null);
          break;
        case 'show_findings': {
          const active = this.activeFeeder();
          const findings = action.findings ?? [];
          if (!active || (action.feeder && action.feeder !== active) ||
              findings.some(f => f.feeder_code && f.feeder_code !== active)) break;
          this.clearFindings();
          this.reports.publish(this.reports.ticket(), 'Validation', findings);
          break;
        }
        case 'download':
          if (action.url) window.open(action.url, '_blank');
          break;
        case 'open_sketch':
          if (action.sketch) this.sketchJob.set(action.sketch);
          break;
        case 'show_overlay':
          if (action.view === '3d') await this.enter3d(action.feeder ?? null);
          else if (action.view === 'geo') this.threeD.set(false);
          if (action.study_id) await this.showStudyOverlay(action.study_id, action.overlay ?? null, action.level ?? null, action.feeder, action.lonlat);
          break;
        case 'show_clearances':
          await this.enter3d(action.feeder ?? null);
          if (this.threeD()) this.mapCommands.next({ kind: 'clearances' });
          break;
        case 'clear_overlay':
          this.clearStudyOverlay();
          break;
        case 'place_substation':
          if (action.code) {
            this.selectTool(null);
            this.placingSubstation.set({ code: action.code, name: action.name ?? action.code });
            if (this.view() !== 'geo') this.view.set('geo');
            this.threeD.set(false);
            this.notify(`Click on the map where ${action.name ?? action.code} is (Esc to skip)`, 'info');
          }
          break;
      }
    }
    if (refresh && this.view() === 'geo') void this.syncMapDetails();
  }

  /**
   * Zoom the view: a step in or out, `fit` (the selected device, else the active feeder, else the ticked feeders;
   * the Schematic view fits the open diagram) or an absolute level (map zoom; a percentage in the Schematic view).
   * A level may arrive as a numeric string; anything else is ignored.
   */
  zoom(to: NonNullable<UiAction['zoom']> | string): void {
    if (to === 'in' || to === 'out') {
      this.mapCommands.next({ kind: 'zoom', step: to === 'in' ? 1 : -1 });
    } else if (to === 'fit') {
      this.fitView();
    } else {
      const level = typeof to === 'number' ? to : to.trim() ? Number(to) : Number.NaN;
      if (Number.isFinite(level)) this.mapCommands.next({ kind: 'zoom', level });
    }
  }

  /** The camera once it shows something; null when it is off, or did not start. */
  async cameraOn(): Promise<Lens | null> {
    for (let left = CAMERA_WAIT_MS; this.camera() === 'starting' && left > 0; left -= 100) {
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
    return this.camera() === 'on' ? this.lens : null;
  }

  private async readSketch(drawing: Drawing): Promise<void> {
    if (this.camera() === 'on' || this.camera() === 'starting') {
      await (await this.cameraOn())?.read(drawing); // a camera that does not start says so itself
    } else {
      this.notify('The camera is off. Turn it on, then say "read this sketch"', 'info');
    }
  }

  private fitView(): void {
    const code = this.activeFeeder();
    if (this.view() === 'schematic') {
      if (code) this.sldFocus.next(code);
      return;
    }
    const fc = this.activeGeojson();
    const sel = this.selected();
    if (fc && sel) {
      const points = fc.features
        .filter((f) => f.properties['layer'] === 'device' && f.properties['type'] === sel.type && String(f.properties['id']) === sel.id)
        .flatMap((f) => (f.geometry.type === 'Point' ? [f.geometry.coordinates as number[]] : (f.geometry.coordinates as number[][])));
      if (points.length) {
        const xs = points.map((p) => p[0]);
        const ys = points.map((p) => p[1]);
        this.mapCommands.next({ kind: 'fit', bbox: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] });
        return;
      }
    }
    if (fc?.bbox) this.mapCommands.next({ kind: 'fit', bbox: fc.bbox });
    else if (code) void this.focusFeeder(code, 'geo', true);
    else this.fitFeeders([...this.mapSelection()]);
  }

  /** Open a panel (hierarchy and layers are the drawer's Network tab). */
  openPanel(panel: UiPanel): void {
    switch (panel) {
      case 'chat':
        if (this.chatCollapsed()) this.toggleChat();
        break;
      case 'drawer':
        if (this.drawerCollapsed()) this.toggleDrawer();
        break;
      case 'hierarchy':
      case 'layers':
        this.openDrawer('hierarchy');
        break;
      case 'properties':
        if (!this.selectingNow()) this.notify('Select a device on the map or in the diagram to see its properties', 'info');
        this.openDrawer('properties');
        break;
      case 'search':
        this.searchOpen.set(true);
        break;
      case 'findings':
        if (!this.findings().length) this.notify('No findings to show. Ask to validate the feeder first.', 'info');
        this.findingsMinimised.set(false);
        break;
      case 'map_toolbar':
        if (this.toolbarCollapsed()) this.toggleToolbar();
        break;
      case 'help':
        if (this.chatCollapsed()) this.toggleChat();
        this.voiceHelpOpen.set(true);
        break;
      case 'camera':
        if (this.camera() === 'off') this.camera.set('starting');
        else if (!this.camera()) this.notify('There is no camera to use here', 'info');
        break;
    }
  }

  /** Close a panel; `all` closes everything but the assistant (where the voice controls are). */
  closePanel(panel: UiPanel | 'all'): void {
    switch (panel) {
      case 'chat':
        if (!this.chatCollapsed()) this.toggleChat();
        break;
      case 'drawer':
      case 'hierarchy':
      case 'layers':
        if (!this.drawerCollapsed()) this.toggleDrawer();
        break;
      case 'properties':
        if (this.drawerTab() === 'properties') {
          this.drawerTab.set('hierarchy');
          if (!this.drawerCollapsed()) this.toggleDrawer();
        }
        break;
      case 'search':
        this.searchOpen.set(false);
        break;
      case 'findings':
        this.clearFindings();
        break;
      case 'map_toolbar':
        if (!this.toolbarCollapsed()) this.toggleToolbar();
        break;
      case 'help':
        this.voiceHelpOpen.set(false);
        break;
      case 'camera':
        if (this.camera()) this.camera.set('off');
        break;
      case 'all':
        for (const p of ['drawer', 'search', 'findings', 'map_toolbar', 'help', 'camera'] as const) this.closePanel(p);
        this.sldStripOpen.set(false);
        break;
    }
  }

  /**
   * Select elements named by ref (the voice agent's `select_elements`): one device becomes the selected device, so
   * its properties and the diagram follow it; the map and the diagram highlight and frame what was named.
   */
  selectElements(refs: string[]): void {
    if (!refs.length) return;
    const device = refs.length === 1 ? deviceOfRef(refs[0]) : null;
    if (device) this.selected.set(device);
    this.outline(refs);
  }

  /**
   * Outline and frame elements without opening the drawer (`zoom_to_element`, and what was drawn by voice). They are
   * "it" from here on: one device becomes the selected device, and nothing stays selected from before.
   */
  private pointAt(refs: string[]): void {
    this.sldSelected.set([]); // the diagram reports its selection again once it shows them
    this.selectedQuietly = refs.length === 1 ? deviceOfRef(refs[0]) : null;
    this.selected.set(this.selectedQuietly);
    if (refs.length) this.outline(refs, true);
    else this.mapCommands.next({ kind: 'clear_selection' });
  }

  private outline(ids: string[], quiet?: true): void {
    // the diagram is created when the Schematic view opens; until then this waits for it (SldViewComponent)
    this.outlineWaiting = this.view() === 'schematic' && !this.sldStatus() ? { ids, quiet } : null;
    this.mapCommands.next({ kind: 'highlight', ids, severity: 'info', ...(quiet && { quiet }) });
  }

  /** An edit made by voice is stored already: load the feeder again where it is shown, and frame what was drawn. */
  private async showChange(feeder: string | null, refs: string[], list: number): Promise<void> {
    if (!feeder) return;
    this.networkChanged(feeder);
    if (feeder !== this.activeFeeder() || list < this.changeShown) return; // a later edit is shown, and this one with it
    this.changeShown = list;
    await this.focusFeeder(feeder, this.view(), false, true);
    if (list === this.changeShown && feeder === this.activeFeeder()) this.pointAt(refs); // else: a later one won
  }

  /** Select a device and open its properties (the voice agent's `open_properties`). */
  openProperties(ref: string): void {
    const device = deviceOfRef(ref);
    if (!device) {
      this.notify('Only devices have a properties panel', 'info');
      return;
    }
    this.selected.set(device);
    this.outline([ref]);
    this.openDrawer('properties');
  }

  /** Empty the map and diagram selection and close the properties panel. */
  clearSelection(): void {
    this.selected.set(null);
    this.sldSelected.set([]);
    this.mapCommands.next({ kind: 'clear_selection' });
    if (this.drawerTab() === 'properties') this.drawerTab.set('hierarchy');
  }

  /** Feeders an export is about: the open feeder, else every feeder ticked for the current view. */
  exportFeeders(): string[] {
    const active = this.activeFeeder();
    if (active) return [active];
    return [...(this.view() === 'geo' ? this.mapSelection() : this.sldSelection())];
  }

  /** Save the GeoJSON of the open feeder, else of every ticked map feeder (one FeatureCollection). */
  async downloadGeojson(): Promise<void> {
    const codes = this.exportFeeders();
    if (!codes.length) return this.notify('Tick or open a feeder to export', 'info');
    try {
      const own = this.activeGeojson();
      const parts = codes.length === 1 && own ? [own] : await Promise.all(codes.map((c) => firstValueFrom(this.api.geojson(c, 'geo', true))));
      const fc = { type: 'FeatureCollection', features: parts.flatMap((p) => p.features), properties: { feeders: codes } };
      saveBlob(new Blob([JSON.stringify(fc)], { type: 'application/geo+json' }), `${codes.length === 1 ? codes[0] : `${codes.length}-feeders`}.geojson`);
      this.notify(`GeoJSON of ${codes.length === 1 ? codes[0] : `${codes.length} feeders`} saved`, 'success');
    } catch (err: any) {
      this.notify(err?.error?.detail ?? 'The GeoJSON could not be exported', 'error');
    }
  }

  /** Save a .nahb file of the open feeder, else of every ticked feeder of the current view. */
  async downloadNahb(): Promise<void> {
    const codes = this.exportFeeders();
    if (!codes.length) return this.notify('Tick or open a feeder to export', 'info');
    try {
      const blob = await firstValueFrom(this.api.exportNahb(codes));
      saveBlob(blob, `${codes.length === 1 ? codes[0] : `${codes.length}-feeders`}.nahb`);
      this.notify(`${codes.length === 1 ? codes[0] : `${codes.length} feeders`} exported as .nahb`, 'success');
    } catch (err: any) {
      this.notify((await problemText(err)) ?? 'The .nahb file could not be exported', 'error');
    }
  }

  /** Merge a .nahb file into the workspace; feeders that already exist are replaced only after a confirmation. */
  async importNahbFile(file: File): Promise<void> {
    if (!/\.nahb$/i.test(file.name)) return this.notify('Choose a .nahb file', 'error');
    try {
      let result;
      try {
        result = await firstValueFrom(this.api.importNahb(file, file.name));
      } catch (err: any) {
        const clashes: string[] = err?.error?.details?.feeders ?? [];
        if (err?.status !== 400 || !clashes.length) throw err;
        const ok = window.confirm(`${clashes.length} feeder(s) in this file already exist (${clashes.slice(0, 5).join(', ')}${clashes.length > 5 ? ', ...' : ''}). Replace them?`);
        if (!ok) return;
        result = await firstValueFrom(this.api.importNahb(file, file.name, true));
      }
      this.invalidateReports();
      await this.refreshTree();
      this.networkVersion.update((v) => v + 1);
      this.notify(`Imported ${result.feeders} feeder(s) and ${result.diagrams} diagram(s) from ${file.name}`, 'success');
    } catch (err: any) {
      this.notify((await problemText(err)) ?? 'The .nahb file could not be imported', 'error');
    }
  }

  notify(text: string, tone: Toast['tone'] = 'info'): void {
    this.toast.set({ text, tone });
    setTimeout(() => {
      if (this.toast()?.text === text) this.toast.set(null);
    }, 4500);
  }

  readonly tools = TOOLS;
}

const EQUIPMENT_KEY = 'gridplan.equipment';
const SELECTION_KEY = 'gridplan.selection.v1';
const CHAT_KEY = 'gridplan.chatCollapsed';
const DRAWER_KEY = 'gridplan.drawerCollapsed';
const TOOLBAR_KEY = 'gridplan.toolbarCollapsed';
const DRAWER_WIDTH_KEY = 'gridplan.drawerWidth';
const DRAWER_MIN_PX = 280;
const DRAWER_MAX_PX = 900;
/** Ticked map feeders whose devices are loaded; beyond this the map shows their lines only. */
export const MAP_DETAIL_LIMIT = 20;
/** Of them loaded at a time: a browser has six connections to the backend, and the rest of the app needs some too. */
const DETAILS_AT_ONCE = 4;

function readSelection(): { map: string[]; sld: string[] } | null {
  try {
    const raw = JSON.parse(localStorage.getItem(SELECTION_KEY) ?? 'null');
    return raw && Array.isArray(raw.map) && Array.isArray(raw.sld) ? raw : null;
  } catch {
    return null;
  }
}

function readNumber(key: string, fallback: number): number {
  try {
    const v = Number(localStorage.getItem(key));
    return Number.isFinite(v) && v > 0 ? v : fallback;
  } catch {
    return fallback;
  }
}

function readFlag(key: string): boolean {
  try {
    return localStorage.getItem(key) === '1';
  } catch {
    return false;
  }
}

function readChoices(): Record<string, string> {
  try {
    return JSON.parse(localStorage.getItem(EQUIPMENT_KEY) ?? '{}') as Record<string, string>;
  } catch {
    return {};
  }
}

export function flatten(nodes: TreeNode[]): TreeNode[] {
  return nodes.flatMap((n) => [n, ...flatten(n.children)]);
}

/**
 * The refs a validation finding names, as drawn on the map and in the SLD: devices `<type>:<id>`, sections
 * `section:<id>`, nodes `node:<id>`. A conductor (`cable:` / `overhead_line:`) is its section (same id).
 */
export function findingRefs(ids: readonly string[]): string[] {
  const out = new Set<string>();
  for (const id of ids) {
    const i = id.indexOf(':');
    const type = i > 0 ? id.slice(0, i) : '';
    out.add(id);
    if (type === 'cable' || type === 'overhead_line') out.add(`section:${id.slice(i + 1)}`);
  }
  return [...out];
}

/** Runs a job for every item, only some at a time. */
async function inTurns<T, R>(items: readonly T[], atOnce: number, job: (item: T) => Promise<R>): Promise<R[]> {
  const results: R[] = [];
  let next = 0;
  const work = async () => {
    while (next < items.length) {
      const i = next++;
      results[i] = await job(items[i]);
    }
  };
  await Promise.all(Array.from({ length: atOnce }, work));
  return results;
}

function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/** The message of an API problem, also when the body came back as a Blob (file downloads). */
async function problemText(err: any): Promise<string | null> {
  const body = err?.error;
  if (body instanceof Blob) {
    try {
      return JSON.parse(await body.text())?.detail ?? null;
    } catch {
      return null;
    }
  }
  return body?.detail ?? null;
}
