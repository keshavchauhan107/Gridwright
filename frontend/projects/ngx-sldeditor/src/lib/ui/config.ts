/**
 * Host configuration for `<sld-editor>` / `<sld-viewer>`.
 *
 * Everything the React original hard-codes in its chrome (which panels
 * exist, which tools the toolbar offers, the storage key, where the `dark`
 * class goes, the brand title) is a setting here. Two ways to supply it,
 * merged in this order (later wins):
 *
 *   1. `provideSldEditor({...})` in the app / route providers
 *   2. `<sld-editor [config]="{...}">` per instance
 *
 * Unset fields keep the defaults below, which reproduce the original editor.
 */

import { InjectionToken, type Provider } from '@angular/core';
import type { ToolId } from '../core/store';
import type { Locale } from '../core/i18n';
import type { Theme } from '../core/hooks/use-theme';

/** Every piece of chrome that can be switched off. All default to `true`. */
export interface SldEditorFeatures {
  /** Top-left floating bar (brand `title`, File + Export menus, language, theme) — the original demo's DemoTopBar. */
  header: boolean;
  /** File menu (new / open / save / save as). */
  fileMenu: boolean;
  /** Export menu (SVG / PNG / DXF / JSON). */
  exportMenu: boolean;
  /** Undo / redo buttons on the floating toolbar. */
  undoRedo: boolean;
  /** Light / dark toggle in the top bar. */
  themeToggle: boolean;
  /** Language picker in the top bar (needs more than one `locales`). */
  localeSwitcher: boolean;
  /** Properties panel and library popover float over the canvas (default). `false`: the host renders them
   *  (`SldRightPanel` / `SldLibraryPopover` with `docked`) in its own side panel. ngx-sldeditor addition. */
  floatingPanels: boolean;
  /** The bottom-centre floating toolbar (select, pan, busbar, junction, place, wire, draw, layout). */
  toolRail: boolean;
  /** Library popover (symbol palette) shown while the Place tool is active. */
  library: boolean;
  /** Bottom-left Outline tab + panel (element tree). */
  outline: boolean;
  /** Floating right panel (properties / sheet inspector) for the current selection. */
  inspector: boolean;
  /** Health checks (canvas markers + the view toolbar's checks button and popover). */
  health: boolean;
  /** Bottom-right view toolbar (zoom, fit, grid, labels, checks). */
  viewControls: boolean;
  /** Tool-hint pill above the floating toolbar. */
  statusBar: boolean;
  /** Floating contextual toolbar over the selection. */
  contextualToolbar: boolean;
  /** Right-click / long-press context menu on the canvas. */
  contextMenu: boolean;
  /** Global keyboard shortcuts (V, W, B, Ctrl+Z …). */
  keyboardShortcuts: boolean;
  /** First-run onboarding card on an empty canvas. */
  onboarding: boolean;
  /** Element name tooltip on hover. */
  hoverLabel: boolean;
  /** Drawing sheets (paper frames + title block). */
  sheets: boolean;
  /** Free annotation tools (text, rect, ellipse, line, table). */
  annotations: boolean;
  /** Dot grid on the canvas and its toggle button in the view toolbar. */
  grid: boolean;
  /**
   * Built-in symbol parameter form in the element inspector (the library
   * entry's `params`). Switch off when the host renders the device's
   * properties itself through `sldInspectorSection`.
   */
  symbolParams: boolean;
  /**
   * The single-line / circuit diagram switch in the view menu. Off for hosts
   * whose documents are always single-line diagrams.
   */
  diagramTypeSwitch: boolean;
}

export interface SldEditorConfig {
  features: SldEditorFeatures;
  /**
   * Tools offered on the floating toolbar. Tools left out are also
   * unreachable by shortcut. Default: every tool.
   */
  tools: ToolId[];
  /** Brand text at the start of the top bar (empty = none). */
  title: string;
  /** Document persistence in localStorage (the editor singleton only). */
  persistence: { enabled: boolean; key: string };
  /**
   * Where the `dark` class is applied: on `<html>` like the React original
   * (`document`), or only on the editor's root element (`root`).
   */
  themeTarget: 'document' | 'root';
  /** Force the colour mode. Omit to follow the stored choice / OS setting. */
  theme?: Theme;
  /**
   * UI language. Default `'en'`; set to `undefined` (with more `locales`) to
   * follow the stored choice instead.
   */
  locale?: Locale;
  /** Languages offered by the top bar's picker. Default `['en']` (picker hidden). */
  locales: Locale[];
  /**
   * Symbol palette: show only these categories, in this order. Empty = all,
   * in the library's own order.
   */
  libraryCategories: string[];
  /** Symbol kinds hidden from the palette (still render if in a document). */
  hiddenKinds: string[];
  /** Short hint shown above the symbol palette (e.g. which symbols create devices). */
  paletteNote?: string;
  /**
   * Design-token overrides applied as CSS custom properties on the root,
   * using the original's token names, e.g. `{ '--primary': '#0ea5e9', '--radius': '0.375rem' }`.
   */
  tokens: Record<string, string>;
}

export const DEFAULT_FEATURES: SldEditorFeatures = {
  header: true,
  fileMenu: true,
  exportMenu: true,
  undoRedo: true,
  themeToggle: true,
  localeSwitcher: false,
  floatingPanels: true,
  toolRail: true,
  library: true,
  outline: true,
  inspector: true,
  health: true,
  viewControls: true,
  statusBar: true,
  contextualToolbar: true,
  contextMenu: true,
  keyboardShortcuts: true,
  onboarding: true,
  hoverLabel: true,
  sheets: true,
  annotations: true,
  grid: true,
  symbolParams: true,
  diagramTypeSwitch: true,
};

export const ALL_TOOLS: ToolId[] = [
  'select',
  'pan',
  'wire',
  'busbar',
  'junction',
  'place',
  'text',
  'rect',
  'ellipse',
  'line',
  'table',
];

export const DEFAULT_CONFIG: SldEditorConfig = {
  features: DEFAULT_FEATURES,
  tools: ALL_TOOLS,
  title: '',
  persistence: { enabled: true, key: 'ole-editor' },
  themeTarget: 'document',
  // English only by default; the other tables stay in core/i18n for hosts
  // that opt in with `locales` + `features.localeSwitcher`.
  locale: 'en',
  locales: ['en'],
  libraryCategories: [],
  hiddenKinds: [],
  tokens: {},
};

/** What a host passes: any subset, `features` merged key by key. */
export type SldEditorConfigInput = Partial<Omit<SldEditorConfig, 'features' | 'persistence'>> & {
  features?: Partial<SldEditorFeatures>;
  persistence?: Partial<SldEditorConfig['persistence']>;
};

export function mergeConfig(
  base: SldEditorConfig,
  ...inputs: (SldEditorConfigInput | null | undefined)[]
): SldEditorConfig {
  let out: SldEditorConfig = base;
  for (const i of inputs) {
    if (!i) continue;
    out = {
      ...out,
      ...i,
      features: { ...out.features, ...(i.features ?? {}) },
      persistence: { ...out.persistence, ...(i.persistence ?? {}) },
      tokens: { ...out.tokens, ...(i.tokens ?? {}) },
    } as SldEditorConfig;
  }
  return out;
}

/** App-level configuration (merged over `DEFAULT_CONFIG`). */
export const SLD_EDITOR_CONFIG = new InjectionToken<SldEditorConfig>('SLD_EDITOR_CONFIG', {
  providedIn: 'root',
  factory: () => DEFAULT_CONFIG,
});

/**
 * Configure every `<sld-editor>` / `<sld-viewer>` under this injector.
 *
 * ```ts
 * bootstrapApplication(App, {
 *   providers: [provideSldEditor({ title: 'Grid SLD', features: { onboarding: false } })],
 * });
 * ```
 */
export function provideSldEditor(config: SldEditorConfigInput = {}): Provider[] {
  return [{ provide: SLD_EDITOR_CONFIG, useValue: mergeConfig(DEFAULT_CONFIG, config) }];
}
