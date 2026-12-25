/**
 * Pure palette helpers from the React original's `components/LibraryPopover.tsx`
 * (grouping, category order, collapsed-state persistence), plus the host
 * configuration filter (`libraryCategories`, `hiddenKinds`) the Angular port
 * adds on top.
 */

import { CATEGORY_ORDER } from '../../core/element-library';
import { isCustomKind } from '../../core/compiler';
import { entryFitsDiagramType } from '../../core/model/diagram-type';
import type { DiagramType, LibraryEntry } from '../../core/model';

export const PALETTE_COLLAPSE_STORAGE_KEY = 'ole-palette-collapsed';

/**
 * Library entry IDs that should NOT appear in the palette. The bus is drawn
 * via the dedicated busbar tool (click + drag); having it in the element
 * grid would confuse users into trying to drop it like a fixed-size symbol.
 */
export const PALETTE_HIDDEN_IDS = new Set<string>(['busbar']);

/**
 * Synthetic category for the symbols this document defines itself.
 *
 * Named for the DOCUMENT, not the user: a forked or shared drawing carries the
 * original author's symbols, and calling those "mine" would be a lie in the
 * one case where knowing the difference matters most. The point of separating
 * them at all is that a custom symbol is local vocabulary — it will not be in
 * anyone else's palette, and it is the only kind you can delete.
 */
export const CUSTOM_CATEGORY = '__custom__';

/**
 * Group the palette by category.
 *
 * Derived from the document's merged library rather than snapshotted at module
 * load: a kind this drawing defines itself has to appear here, and it does not
 * exist until the file is open.
 *
 * With `type`, only the symbols that belong in that drawing type are listed
 * (`entryFitsDiagramType`): a 3-pole contactor has no place in a single-line
 * palette, a busduct none in a circuit diagram's. Search uses the same list.
 *
 * `hidden` (port addition): host-configured kinds left out of the palette.
 */
export function groupByCategory(
  library: ReadonlyMap<string, LibraryEntry>,
  type?: DiagramType,
  hidden?: ReadonlySet<string>,
): Record<string, LibraryEntry[]> {
  const out: Record<string, LibraryEntry[]> = {};
  for (const entry of library.values()) {
    if (PALETTE_HIDDEN_IDS.has(entry.id)) continue;
    if (hidden?.has(entry.id)) continue;
    if (type && !entryFitsDiagramType(entry, type)) continue;
    const cat = isCustomKind(entry.id) ? CUSTOM_CATEGORY : entry.category;
    (out[cat] ??= []).push(entry);
  }
  return out;
}

/**
 * Category display order. `only` (port addition, `config.libraryCategories`):
 * when non-empty, show just these categories in this order. The document's
 * own symbols stay first either way — they are what the drawing uses and
 * cannot be found anywhere else.
 */
export function categoryIds(
  byCat: Record<string, LibraryEntry[]>,
  only: readonly string[] = [],
): string[] {
  const custom = byCat[CUSTOM_CATEGORY]?.length ? [CUSTOM_CATEGORY] : [];
  if (only.length) {
    return [...custom, ...only.filter((c) => c !== CUSTOM_CATEGORY && byCat[c]?.length)];
  }
  const known = new Set<string>([...CATEGORY_ORDER, CUSTOM_CATEGORY]);
  const extras = Object.keys(byCat).filter((c) => !known.has(c));
  return [
    // First, and only when the document has any: the thing you just made is
    // what you are looking for, and it is at the top of the list.
    ...custom,
    ...CATEGORY_ORDER.filter((c) => byCat[c]?.length),
    ...extras,
  ];
}

export function readPaletteCollapsed(): Set<string> {
  try {
    const raw = window.localStorage.getItem(PALETTE_COLLAPSE_STORAGE_KEY);
    if (!raw) return new Set();
    const arr = JSON.parse(raw) as unknown;
    return Array.isArray(arr) ? new Set(arr.filter((x) => typeof x === 'string')) : new Set();
  } catch {
    return new Set();
  }
}

export function writePaletteCollapsed(s: Set<string>): void {
  try {
    window.localStorage.setItem(PALETTE_COLLAPSE_STORAGE_KEY, JSON.stringify([...s]));
  } catch {
    // ignore
  }
}
