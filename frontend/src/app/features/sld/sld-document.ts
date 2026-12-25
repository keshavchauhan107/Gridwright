// Pure helpers for the SLD document (docs/sld-document.md): refs, symbol kind <-> device type, selection
// mapping, and what a save result means for the editor. No Angular, and only *type* imports from the
// editor library, so eager code (the map's properties sheet, the sketch review) can use them without
// pulling the editor into the initial bundle.
import type { DiagramFile, Element } from 'ngx-sldeditor';

import type { SldSaveResult } from '../../core/models';

/** Network device type -> symbol kind (contract §2; `switch`/`spot_load` variants are chosen by the backend). */
export const KIND_OF_DEVICE: Readonly<Record<string, string>> = {
  source: 'grid-source',
  breaker: 'breaker',
  switch: 'load-switch',
  fuse: 'fuse',
  recloser: 'recloser',
  sectionalizer: 'sectionalizer',
  regulator: 'voltage-regulator',
  transformer: 'transformer-2w',
  shunt_capacitor: 'shunt-capacitor',
  spot_load: 'load',
  pv: 'pv',
  bess: 'battery',
  generator: 'genset',
};

/** Symbol kind placed in the editor -> network device type it becomes on save (contract §2, reverse table). */
export const DEVICE_OF_KIND: Readonly<Record<string, string>> = {
  breaker: 'breaker',
  'load-switch': 'switch',
  disconnector: 'switch',
  'fuse-switch-disconnector': 'switch',
  fuse: 'fuse',
  recloser: 'recloser',
  sectionalizer: 'sectionalizer',
  'voltage-regulator': 'regulator',
  'transformer-2w': 'transformer',
  autotransformer: 'transformer',
  'shunt-capacitor': 'shunt_capacitor',
  load: 'spot_load',
  generator: 'spot_load',
  pv: 'pv',
  battery: 'bess',
  genset: 'generator',
  'grid-source': 'source',
};

/** Palette categories offered in the app, in this order. Drawing-only ones are kept for annotation. */
export const PALETTE_CATEGORIES = [
  'source',
  'switching',
  'protection',
  'transformer',
  'compensation',
  'load',
  'renewable',
  'storage',
  'busbar',
  'instrument-transformer',
  'measurement',
  'grounding',
] as const;

/** Categories whose symbols are offered as drawing-only (no network device). */
const DRAWING_ONLY_CATEGORIES = new Set(['protection', 'instrument-transformer', 'measurement', 'grounding']);
/** Drawing-only symbols from otherwise network categories that make sense on a feeder SLD. */
const DRAWING_ONLY_KINDS = new Set(['earth', 'earthing-switch', 'busbar']);

export const PALETTE_NOTE =
  'Switches, breakers, fuses, reclosers, sectionalizers, regulators, transformers, capacitors, loads, ' +
  'PV, batteries, generators and sources become network devices when the diagram is saved. Meters, CTs/PTs, relays, ' +
  'arresters and earthing are drawing only.';

/** Minimal shape of a library entry (the editor's `LibraryEntry`). */
export interface PaletteEntry {
  id: string;
  category: string;
  diagramTypes?: readonly string[];
}

/**
 * Symbols to hide from the palette: everything that is neither a mapped device kind nor a drawing-only
 * measurement / protection / grounding symbol, and every circuit-diagram-only symbol.
 */
export function hiddenKindsFor(entries: readonly PaletteEntry[]): string[] {
  return entries
    .filter((e) => {
      const circuitOnly = !!e.diagramTypes?.length && !e.diagramTypes.includes('sld');
      if (circuitOnly) return true;
      if (e.id in DEVICE_OF_KIND) return false;
      if (DRAWING_ONLY_KINDS.has(e.id)) return false;
      return !DRAWING_ONLY_CATEGORIES.has(e.category);
    })
    .map((e) => e.id);
}

// ------------------------------------------------------------------ refs
export type RefKind = 'device' | 'source' | 'node' | 'section';
export interface ParsedRef {
  kind: RefKind;
  type: string;
  id: string;
}

/** `"breaker:CB12"` -> device breaker CB12; `"node:N4"`, `"section:S1"`, `"source:S"`. Ids may contain ':'. */
export function parseRef(ref: string | null | undefined): ParsedRef | null {
  if (!ref) return null;
  const cut = ref.indexOf(':');
  if (cut <= 0 || cut === ref.length - 1) return null;
  const type = ref.slice(0, cut);
  const id = ref.slice(cut + 1);
  const kind: RefKind = type === 'node' ? 'node' : type === 'section' ? 'section' : type === 'source' ? 'source' : 'device';
  return { kind, type, id };
}

/** The network device a ref names (what `store.selected` holds), or null for nodes, sections and the source. */
export function deviceOfRef(ref: string | null | undefined): { type: string; id: string } | null {
  const p = parseRef(ref);
  return p && p.kind === 'device' ? { type: p.type, id: p.id } : null;
}

export function refOfDevice(sel: { type: string; id: string }): string {
  return `${sel.type}:${sel.id}`;
}

type Doc = Pick<DiagramFile, 'elements' | 'buses' | 'junctions' | 'wires'>;

/** The `ref` of a drawn item by id (element, bus, junction or wire). */
export function refOfId(doc: Doc, id: string): string | null {
  return (
    doc.elements.find((e) => e.id === id)?.ref ??
    doc.buses?.find((b) => b.id === id)?.ref ??
    doc.junctions?.find((j) => j.id === id)?.ref ??
    doc.wires?.find((w) => w.id === id)?.ref ??
    null
  );
}

/** Element / bus / junction id drawing a ref (the first one; a ref names one item, wires aside). */
export function idOfRef(doc: Doc, ref: string): string | null {
  return (
    doc.elements.find((e) => e.ref === ref)?.id ??
    doc.buses?.find((b) => b.ref === ref)?.id ??
    doc.junctions?.find((j) => j.ref === ref)?.id ??
    null
  );
}

/** Every drawn id (wires included) whose ref is in `refs`. */
export function idsOfRefs(doc: Doc, refs: Iterable<string>): string[] {
  const want = new Set(refs);
  if (!want.size) return [];
  const out: string[] = [];
  for (const list of [doc.elements, doc.buses ?? [], doc.junctions ?? [], doc.wires ?? []] as { id: string; ref?: string }[][]) {
    for (const item of list) if (item.ref && want.has(item.ref)) out.push(item.id);
  }
  return out;
}

/**
 * Selection after the document was replaced by a re-rendered one: an item keeps being selected when the new
 * document draws the same ref, or (for items without ref) still has the same id.
 */
export function remapSelection(before: Doc, after: Doc, ids: readonly string[]): string[] {
  const out: string[] = [];
  for (const id of ids) {
    const ref = refOfId(before, id);
    const next = ref ? idOfRef(after, ref) : null;
    if (next) out.push(next);
    else if (!ref && (after.elements.some((e) => e.id === id) || after.buses?.some((b) => b.id === id) || after.junctions?.some((j) => j.id === id))) {
      out.push(id);
    }
  }
  return [...new Set(out)];
}

// ------------------------------------------------------------------ what a drawn element is
export type ElementRole =
  | { role: 'device'; type: string; id: string }
  | { role: 'source'; id: string }
  | { role: 'new'; type: string }
  | { role: 'drawing' };

export function roleOf(el: Pick<Element, 'kind' | 'ref'>): ElementRole {
  const p = parseRef(el.ref);
  if (p?.kind === 'device') return { role: 'device', type: p.type, id: p.id };
  if (p?.kind === 'source') return { role: 'source', id: p.id };
  const type = DEVICE_OF_KIND[el.kind];
  return type ? { role: 'new', type } : { role: 'drawing' };
}

// ------------------------------------------------------------------ saving
export interface SaveOutcome {
  revision: number;
  /** Document to put into the editor (the re-rendered one), or null to keep the editor's. */
  replaceWith: DiagramFile | null;
  /** The editor holds edits the server has not seen yet: save again. */
  stillDirty: boolean;
  /** The network changed: refresh map data and properties, and tell the user. */
  networkChanged: boolean;
  /** Toast text, if any. */
  notice: string | null;
}

/**
 * What a `PUT /sld` result means for the editor. `sent` is the document that was saved, `current` the editor's
 * document now (the user may have kept drawing while the request was in flight).
 *
 * - Geometry-only save (`network_changed` false): keep the editor's document (no reload, no lost undo history);
 *   only the revision moves on. Edits made meanwhile are saved next.
 * - The network changed: the returned diagram carries refs for the new items, so it replaces the editor's
 *   (otherwise the next save would create those devices again). Edits made during the request are dropped
 *   and the user is told so.
 */
export function outcomeOfSave(sent: DiagramFile, current: DiagramFile, result: SldSaveResult): SaveOutcome {
  const editedMeanwhile = current !== sent;
  if (!result.network_changed) {
    return { revision: result.revision, replaceWith: null, stillDirty: editedMeanwhile, networkChanged: false, notice: null };
  }
  const summary = result.summary?.length ? result.summary.join('; ') : `${result.commands} network change${result.commands === 1 ? '' : 's'} applied`;
  return {
    revision: result.revision,
    replaceWith: result.diagram,
    stillDirty: false,
    networkChanged: true,
    notice: editedMeanwhile ? `${summary}. The edit made while saving was not kept: please redo it.` : summary,
  };
}

export type SaveFailure =
  | { kind: 'conflict'; message: string }
  | { kind: 'invalid'; messages: string[] }
  | { kind: 'error'; message: string };

/** Classify a failed save (HttpErrorResponse-like): 409 stale revision, 422 unmappable diagram, other. */
export function failureOfSave(err: unknown): SaveFailure {
  const e = err as { status?: number; error?: { detail?: unknown; messages?: unknown } } | null;
  const status = e?.status;
  const detail = e?.error?.detail ?? e?.error?.messages;
  const messages = messagesOf(detail);
  if (status === 409) return { kind: 'conflict', message: messages[0] ?? 'The diagram was changed elsewhere' };
  if (status === 422) return { kind: 'invalid', messages: messages.length ? messages : ['The diagram cannot be mapped to the network'] };
  return { kind: 'error', message: messages[0] ?? 'The diagram could not be saved' };
}

function messagesOf(detail: unknown): string[] {
  if (!detail) return [];
  if (typeof detail === 'string') return [detail];
  if (Array.isArray(detail)) return detail.flatMap((d) => messagesOf(d));
  if (typeof detail === 'object') {
    const o = detail as Record<string, unknown>;
    if (Array.isArray(o['messages'])) return messagesOf(o['messages']);
    if (typeof o['msg'] === 'string') return [o['msg'] as string];
    if (typeof o['message'] === 'string') return [o['message'] as string];
  }
  return [];
}

/** An empty document for a feeder whose diagram is still loading. */
export function emptyDocument(code: string): DiagramFile {
  return { version: '1', meta: { title: code }, elements: [], buses: [], junctions: [], wires: [], layout: {} };
}

/** Underlay of a document (contract §3), with an optional opacity override and the href resolved. */
export function underlayOf(
  doc: DiagramFile | null | undefined,
  resolve: (href: string) => string,
  opacity?: number,
): NonNullable<NonNullable<DiagramFile['meta']>['gridplan']>['underlay'] | null {
  const u = doc?.meta?.gridplan?.underlay;
  if (!u?.href) return null;
  return { ...u, href: resolve(u.href), ...(opacity !== undefined ? { opacity } : {}) };
}
