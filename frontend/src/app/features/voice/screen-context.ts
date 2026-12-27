import type { ScreenContext } from '../../core/models';
import type { WorkspaceStore } from '../../core/workspace.store';

/** At most this many selected items are sent (docs/voice-control.md §4). */
export const SELECTION_CAP = 50;
/**
 * Field lengths the backend accepts (`gridplan.voice.context`); a longer value would fail the whole request. Names
 * are shortened; ids that do not fit are left out (a shortened id would name something else).
 */
const MAX = { id: 64, name: 120, itemType: 40, itemId: 128, tab: 32, status: 32 } as const;

/**
 * What is on screen right now, as a structured snapshot of the WorkspaceStore (docs/voice-control.md §2 and §4).
 * Sent with every chat message and every voice utterance, so the agents can resolve "this feeder", "it" or "the
 * selected breaker". Empty values (null, undefined, "", [] and {}) are dropped; `false` and `0` are kept because they
 * say something (the chat is closed, no findings). Reading it inside an effect tracks every signal it depends on.
 */
export function buildScreenContext(store: WorkspaceStore): ScreenContext {
  const view = store.view();
  const active = store.activeFeeder();
  const node = store.activeFeederNode();
  const selected = store.selected();
  const sldStatus = store.sldStatus();
  const overlay = store.studyOverlay();
  const tab = store.drawerTab();
  const drawerOpen = !store.drawerCollapsed();
  store.mapMoves(); // the map's viewport is read imperatively below: depend on its "moved" signal
  const camera = store.camera();

  const selection: { type: string; id: string; label?: string }[] = [];
  const seen = new Set<string>();
  const add = (s: { type: string; id: string }) => {
    const key = `${s.type}:${s.id}`;
    if (seen.has(key) || selection.length >= SELECTION_CAP || !itemFits(s)) return;
    seen.add(key);
    selection.push({ type: s.type, id: s.id });
  };
  if (selected) add(selected);
  if (view === 'schematic') store.sldSelected().forEach(add);

  const viewport = view === 'geo' ? safe(() => store.mapViewport?.() ?? null) : null;

  const context: ScreenContext = {
    view,
    active_feeder: fit(active, MAX.id),
    active_feeder_name: node?.name && node.name !== active ? node.name.slice(0, MAX.name) : undefined,
    selection,
    selected: selected && itemFits(selected) ? { type: selected.type, id: selected.id } : undefined,
    panels: {
      chat: !store.chatCollapsed(),
      drawer: drawerOpen,
      drawer_tab: drawerOpen ? fit(tab, MAX.tab) : undefined,
      search: store.searchOpen(),
      properties: drawerOpen && tab === 'properties' && store.selectingNow(),
      findings: store.findings().length,
      sketch_job: fit(store.sketchJob(), MAX.id),
      map_toolbar: !store.toolbarCollapsed(),
      sld_strip: view === 'schematic' ? store.sldStripOpen() : undefined,
      help: store.voiceHelpOpen() || undefined,
    },
    map: viewport
      ? { center: [round(viewport.center[0], 5), round(viewport.center[1], 5)], zoom: round(viewport.zoom, 2),
          bbox: viewport.bbox.map((v) => round(v, 5)) as [number, number, number, number] }
      : undefined,
    sld: view === 'schematic' ? { open: !!sldStatus, has_selection: store.sldHasSelection(), status: fit(sldStatus?.state, MAX.status) } : undefined,
    tool: fit(store.activeTool()?.id, MAX.id),
    overlay: overlay && fit(overlay.study_id, MAX.id) ? { study_id: overlay.study_id, name: overlay.name.slice(0, MAX.id) } : undefined,
    last_study_id: fit(store.lastStudyId(), MAX.id),
    camera: camera === 'starting' ? 'on' : (camera ?? undefined),
  };
  return dropEmpty(context) as ScreenContext;
}

/** A copy without null, undefined, "", [] and {} (recursively); `false` and `0` stay. */
export function dropEmpty(value: unknown): unknown {
  if (Array.isArray(value)) {
    const items = value.map(dropEmpty).filter((v) => !isEmpty(v));
    return items;
  }
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) {
      const clean = dropEmpty(v);
      if (!isEmpty(clean)) out[k] = clean;
    }
    return out;
  }
  return value;
}

function isEmpty(v: unknown): boolean {
  if (v === null || v === undefined || v === '') return true;
  if (Array.isArray(v)) return v.length === 0;
  if (typeof v === 'object') return Object.keys(v as object).length === 0;
  if (typeof v === 'number') return !Number.isFinite(v);
  return false;
}

/** The value when it fits the backend's length limit, else nothing. */
function fit(v: string | null | undefined, max: number): string | undefined {
  return v && v.length <= max ? v : undefined;
}

function itemFits(s: { type: string; id: string }): boolean {
  return !!s.id && s.id.length <= MAX.itemId && (s.type ?? '').length <= MAX.itemType;
}

function round(v: number, digits: number): number {
  const f = 10 ** digits;
  return Math.round(v * f) / f;
}

function safe<T>(read: () => T): T | null {
  try {
    return read();
  } catch {
    return null; // the map is being torn down
  }
}
