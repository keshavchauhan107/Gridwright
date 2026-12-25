/**
 * Pure helpers shared by the chrome components (tool rail, status bar, view
 * controls). Ported from the bodies of the React original's
 * `FloatingToolbar.tsx` / `ViewToolbar.tsx` — the logic is 1:1, only lifted
 * out of the components so it can be unit-tested without Angular.
 */

import {
  Cable,
  Circle,
  CircleDot,
  Equal,
  Hand,
  Minus,
  MousePointer2,
  Shapes,
  Slash,
  Square,
  Table,
  Type,
} from 'lucide';
import type { LocaleKey } from '../../core/i18n';
import { termKey } from '../../core/i18n/circuit-terms';
import {
  LABEL_FONT_SIZE,
  LABEL_FONT_SIZE_MAX,
  LABEL_FONT_SIZE_MIN,
} from '../../core/lib/element-labels';
import { annotationKind, type DiagramFile } from '../../core/model';
import { soleSelectedAnnotation, type EditorState, type ToolId } from '../../core/store';
import type { SldIcon } from '../shared/icon.component';

// ------------------------------------------------------------------ tools

export interface ToolDef {
  id: ToolId;
  labelKey: LocaleKey;
  hotkey: string;
  descriptionKey: LocaleKey;
  icon: SldIcon;
  /** Render a divider after this tool (visually groups the toolbar). */
  groupBreakAfter?: boolean;
  /** Tool action: switch active tool (with optional placeKind preset). */
  switchTo: ToolId;
  /**
   * `undefined` = keep current placeKind; `null` = clear; string = preset.
   */
  presetPlaceKind?: string | null;
  /**
   * Part of the free-drawing cluster, which collapses behind one button.
   * These five are the only tools that draw decoration rather than electrical
   * model, they are used far less often than the model tools, and laid out
   * flat they were half the bar.
   */
  drawing?: boolean;
}

export const TOOLS: readonly ToolDef[] = [
  { id: 'select', labelKey: 'tool.select', hotkey: 'V', descriptionKey: 'tool.selectHint', icon: MousePointer2, switchTo: 'select' },
  { id: 'pan', labelKey: 'tool.pan', hotkey: 'H', descriptionKey: 'tool.panHint', icon: Hand, switchTo: 'pan', groupBreakAfter: true },
  { id: 'busbar', labelKey: 'tool.bus', hotkey: 'B', descriptionKey: 'tool.busHint', icon: Minus, switchTo: 'busbar' },
  { id: 'junction', labelKey: 'tool.junction', hotkey: 'J', descriptionKey: 'tool.junctionHint', icon: CircleDot, switchTo: 'junction' },
  { id: 'place', labelKey: 'tool.place', hotkey: 'P', descriptionKey: 'tool.placeHint', icon: Shapes, switchTo: 'place' },
  { id: 'wire', labelKey: 'tool.wire', hotkey: 'W', descriptionKey: 'tool.wireHint', icon: Cable, switchTo: 'wire', groupBreakAfter: true },
  // Annotation cluster — decoration over the electrical model.
  { id: 'text', labelKey: 'tool.text', hotkey: 'T', descriptionKey: 'tool.textHint', icon: Type, switchTo: 'text', drawing: true },
  { id: 'rect', labelKey: 'tool.rect', hotkey: 'F', descriptionKey: 'tool.rectHint', icon: Square, switchTo: 'rect', drawing: true },
  { id: 'ellipse', labelKey: 'tool.ellipse', hotkey: 'O', descriptionKey: 'tool.ellipseHint', icon: Circle, switchTo: 'ellipse', drawing: true },
  { id: 'line', labelKey: 'tool.line', hotkey: 'L', descriptionKey: 'tool.lineHint', icon: Slash, switchTo: 'line', drawing: true },
  { id: 'table', labelKey: 'tool.table', hotkey: 'D', descriptionKey: 'tool.tableHint', icon: Table, switchTo: 'table', drawing: true },
];

/** The free-drawing cluster, in menu order. */
export const DRAWING_TOOLS = TOOLS.filter((d) => d.drawing);
/** Everything that stays on the rail itself. */
export const BAR_TOOLS = TOOLS.filter((d) => !d.drawing);

/**
 * Square + circle, overlapping. Deliberately not lucide's `Shapes` (that is
 * the Place tool's icon) and not a pencil, which would promise freehand
 * drawing this editor does not do.
 */
export const DRAW_GLYPH: SldIcon = [
  'svg',
  { xmlns: 'http://www.w3.org/2000/svg', viewBox: '0 0 16 16', fill: 'none', stroke: 'currentColor', 'stroke-linejoin': 'round' },
  [
    ['rect', { x: '1.25', y: '1.25', width: '8.5', height: '8.5', rx: '1' }],
    ['circle', { cx: '10.5', cy: '10.5', r: '4.25' }],
  ],
];

/**
 * How a bar tool presents itself in this drawing type. On a circuit diagram
 * the busbar tool is the Rail tool — same gesture, same `Bus`, but its own
 * name, hint and icon (two rails: L over N, +24V over 0V); the wire and place
 * hints say "rail" there too (see `i18n/circuit-terms`).
 */
export function presentTool(def: ToolDef, circuit: boolean): ToolDef {
  const labelKey = termKey(def.labelKey, circuit);
  const descriptionKey = termKey(def.descriptionKey, circuit);
  const icon = circuit && def.id === 'busbar' ? Equal : def.icon;
  if (labelKey === def.labelKey && descriptionKey === def.descriptionKey && icon === def.icon) {
    return def;
  }
  return { ...def, labelKey, descriptionKey, icon };
}

// ------------------------------------------------------------- tool hint

/** The store slice the tool hint reads. */
export interface ToolHintInput {
  activeTool: ToolId;
  placeKind: string | null;
  placeFrom: boolean;
  wireFrom: boolean;
  busbarStart: boolean;
  circuit: boolean;
  hasSelection: boolean;
  editingAnnotation: boolean;
  /** Kind of the solo selected annotation, if any. */
  annSelKind: string | null;
}

export interface ToolHintOut {
  text: LocaleKey;
  /** The trailing "· Esc …" part, or null. */
  cancel: LocaleKey | null;
}

export function toolHintInput(s: EditorState, circuit: boolean): ToolHintInput {
  // Only a solo annotation gets the "click again to edit" hint — a mixed
  // selection falls through to the generic selection hint.
  const id = soleSelectedAnnotation(s);
  const a = id ? s.diagram.annotations?.find((x) => x.id === id) : undefined;
  return {
    activeTool: s.activeTool,
    placeKind: s.placeKind,
    placeFrom: s.placeFromTerminal != null,
    wireFrom: s.wireDragFrom != null,
    busbarStart: s.busbarDrawStart != null,
    circuit,
    hasSelection: s.selection.length > 0 || s.selectedNode != null,
    editingAnnotation: s.editingAnnotation != null,
    annSelKind: a ? annotationKind(a) : null,
  };
}

export function sameHintInput(a: ToolHintInput, b: ToolHintInput): boolean {
  return (
    a.activeTool === b.activeTool &&
    a.placeKind === b.placeKind &&
    a.placeFrom === b.placeFrom &&
    a.wireFrom === b.wireFrom &&
    a.busbarStart === b.busbarStart &&
    a.circuit === b.circuit &&
    a.hasSelection === b.hasSelection &&
    a.editingAnnotation === b.editingAnnotation &&
    a.annSelKind === b.annSelKind
  );
}

/**
 * Short usage hint for whichever tool is active (the original's `ToolHint`).
 * Keeps users oriented without forcing them to discover a tooltip — most
 * tools have a non-obvious gesture and the hint paid off in usability tests.
 */
export function toolHint(i: ToolHintInput): ToolHintOut | null {
  // Rails, not buses, on a circuit diagram (see `i18n/circuit-terms`).
  const tt = (key: LocaleKey) => termKey(key, i.circuit);
  // Editing an annotation overrides the tool hint — point at the confirm /
  // cancel affordances (keys + the floating ✓ / ✕ buttons).
  if (i.editingAnnotation) return { text: 'mode.annEditing', cancel: null };

  let text: LocaleKey | null = null;
  let cancelHint = false;
  switch (i.activeTool) {
    case 'select':
      if (i.annSelKind) {
        // A free annotation is selected — tell the user it's editable.
        text =
          i.annSelKind === 'table'
            ? 'mode.annTableSel'
            : i.annSelKind === 'text'
              ? 'mode.annTextSel'
              : 'mode.annShapeSel';
        cancelHint = true;
        break;
      }
      text = i.hasSelection ? 'mode.selectWithSel' : 'mode.selectEmpty';
      if (i.hasSelection) cancelHint = true;
      break;
    case 'pan':
      text = 'mode.pan';
      break;
    case 'wire':
      text = i.wireFrom ? tt('mode.wireDragging') : 'mode.wireInit';
      cancelHint = true;
      break;
    case 'busbar':
      text = i.busbarStart ? tt('mode.busDragging') : tt('mode.busInit');
      cancelHint = true;
      break;
    case 'junction':
      text = 'mode.junction';
      cancelHint = true;
      break;
    case 'place':
      if (!i.placeKind) text = 'mode.placeNoKind';
      else if (i.placeFrom) text = 'mode.placeFromTerm';
      else text = tt('mode.placeNormal');
      cancelHint = true;
      break;
    case 'text':
    case 'rect':
    case 'ellipse':
    case 'line':
    case 'table':
      text = `mode.${i.activeTool}` as LocaleKey;
      cancelHint = true;
      break;
  }
  if (!text) return null;
  // In select mode right-click opens the context menu rather than cancelling,
  // so only Esc clears the selection. In drawing tools right-click also cancels.
  const cancel: LocaleKey = i.activeTool === 'select' ? 'mode.escSelect' : 'mode.escOther';
  return { text, cancel: cancelHint ? cancel : null };
}

// ---------------------------------------------------------------- layout

export interface LayoutActions {
  hasAnyElement: boolean;
  hasArrangedAny: boolean;
  hasGapsAll: boolean;
  hasSelection: boolean;
  selectionHasArranged: boolean;
  selectionHasGaps: boolean;
}

export function layoutActions(diagram: DiagramFile, selection: readonly string[]): LayoutActions {
  const explicit = diagram.layout ?? {};
  return {
    hasAnyElement: diagram.elements.length > 0,
    hasArrangedAny: Object.keys(explicit).length > 0,
    hasGapsAll: diagram.elements.some((el) => !explicit[el.id]),
    hasSelection: selection.length > 0,
    selectionHasArranged: selection.some((id) => !!explicit[id]),
    selectionHasGaps: selection.some((id) => !explicit[id]),
  };
}

// ------------------------------------------------------------------ zoom

export const ZOOM_STEPS = [0.02, 0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3, 4, 6, 8] as const;
export const MIN_SCALE = 0.02;
export const MAX_SCALE = 8;

export function clamp(v: number, lo: number, hi: number): number {
  return v < lo ? lo : v > hi ? hi : v;
}

export function nextZoomIn(cur: number): number {
  return ZOOM_STEPS.find((z) => z > cur + 1e-6) ?? MAX_SCALE;
}

export function nextZoomOut(cur: number): number {
  for (let i = ZOOM_STEPS.length - 1; i >= 0; i--) {
    if (ZOOM_STEPS[i] < cur - 1e-6) return ZOOM_STEPS[i];
  }
  return MIN_SCALE;
}

// ----------------------------------------------------------- label sizes

/**
 * Label type sizes offered by the size stepper, in canvas units. A ladder
 * rather than ±1 so a couple of clicks gets from the 7px default to something
 * readable on an A4 print (the reason this control exists); bounded by
 * LABEL_FONT_SIZE_MIN/MAX, the same range the free-text annotation picker has
 * always offered.
 */
export const LABEL_SIZE_STEPS = [
  LABEL_FONT_SIZE_MIN,
  6,
  LABEL_FONT_SIZE,
  8,
  9,
  10,
  12,
  14,
  16,
  20,
  24,
  28,
  LABEL_FONT_SIZE_MAX,
] as const;

export function nextLabelSize(cur: number, dir: 1 | -1): number {
  if (dir > 0) return LABEL_SIZE_STEPS.find((s) => s > cur) ?? LABEL_FONT_SIZE_MAX;
  for (let i = LABEL_SIZE_STEPS.length - 1; i >= 0; i--) {
    if (LABEL_SIZE_STEPS[i] < cur) return LABEL_SIZE_STEPS[i];
  }
  return LABEL_FONT_SIZE_MIN;
}

// ------------------------------------------------------------------ grid

const GRID_STORAGE_KEY = 'ole-grid';

/** Stored grid choice, or null when the user never toggled it. */
export function readGrid(): boolean | null {
  try {
    const v = window.localStorage.getItem(GRID_STORAGE_KEY);
    return v == null ? null : v === '1';
  } catch {
    return null;
  }
}

export function writeGrid(v: boolean): void {
  try {
    window.localStorage.setItem(GRID_STORAGE_KEY, v ? '1' : '0');
  } catch {
    // ignore
  }
}

// -------------------------------------------------------------- tooltips

/**
 * Format a `data-sld-tip` value: `Label  Hotkey` on the first line, the
 * description wrapped underneath (the kit's tooltip is `white-space: pre`, so
 * long hints are broken at word boundaries — or anywhere for CJK text).
 */
export function tip(label: string, hotkey?: string | null, description?: string | null, width = 46): string {
  const head = hotkey ? `${label}  ${hotkey}` : label;
  return description ? `${head}\n${wrap(description, width)}` : head;
}

export function wrap(text: string, width: number): string {
  const out: string[] = [];
  let line = '';
  // Words for spaced scripts; single characters for CJK runs.
  const tokens = text.match(/[　-鿿＀-￯]|[^\s　-鿿＀-￯]+|\s+/g) ?? [];
  const cjkWidth = Math.ceil(width / 2);
  let units = 0;
  for (const tok of tokens) {
    if (/^\s+$/.test(tok)) {
      if (line) {
        line += ' ';
        units += 1;
      }
      continue;
    }
    const cjk = /^[　-鿿＀-￯]$/.test(tok);
    const w = cjk ? width / cjkWidth : tok.length;
    if (units + w > width && line.trim()) {
      out.push(line.trimEnd());
      line = '';
      units = 0;
    }
    line += tok;
    units += w;
  }
  if (line.trim()) out.push(line.trimEnd());
  return out.join('\n');
}

// --------------------------------------------------------------- locales

/** A language's own name ("Deutsch", "日本語"), for the language picker. */
export function localeName(loc: string): string {
  try {
    const names = new Intl.DisplayNames([loc], { type: 'language' });
    const n = names.of(loc);
    if (n && n !== loc) return n.charAt(0).toLocaleUpperCase(loc) + n.slice(1);
  } catch {
    // no Intl.DisplayNames
  }
  return loc.toUpperCase();
}
