/**
 * Per-`<sld-editor>` context: the resolved configuration, the theme, the
 * root element, the host callbacks, and the original's two layout contexts
 * (`EditorTierProvider` → `tier`, `BottomBarProvider` → `barMode` /
 * `barWidths` / `reportBar`). Provided by the editor component and injected
 * by every chrome piece to decide what to render.
 */

import { Injectable, computed, signal, type TemplateRef } from '@angular/core';
import type { Underlay } from '../../core/model';
import type { SldInspectorSectionContext } from './inspector-section.directive';
import { DEFAULT_CONFIG, type SldEditorConfig, type SldEditorFeatures } from '../config';
import type { Theme } from '../../core/hooks/use-theme';
import type { ToolId } from '../../core/store';
import { atLeast, tierForWidth, type Tier } from '../../core/hooks/editor-tier';
import {
  pickBarMode,
  type BarMode,
  type BarPart,
  type BarWidths,
} from '../../core/hooks/bottom-bar';

@Injectable()
export class SldEditorContext {
  /** Resolved configuration (app providers merged with the `config` input). */
  readonly config = signal<SldEditorConfig>(DEFAULT_CONFIG);
  /** The editor's `.ole-root` element (set by the editor on init). */
  readonly root = signal<HTMLElement | null>(null);
  /** Current colour mode. */
  readonly theme = signal<Theme>('light');
  /** Host template rendered in the element inspector (`sldInspectorSection`). */
  readonly inspectorSection = signal<TemplateRef<SldInspectorSectionContext> | null>(null);
  /** Image drawn below the diagram (`<sld-editor [underlay]>`). */
  readonly underlay = signal<Underlay | null>(null);

  readonly features = computed(() => this.config().features);

  // ------------------------------------------------------------ layout
  /** The editor's measured width (the original's `useObservedWidth`), null until measured. */
  readonly width = signal<number | null>(null);
  /** Host insets on the left/right edges (`--ole-left-inset` / `--ole-right-inset`, px). The bottom row is laid
   *  out between them, so a host's side chrome never makes the bars overlap (ngx-sldeditor addition). */
  readonly insets = signal<{ left: number; right: number }>({ left: 0, right: 0 });
  /** Width available to the bottom row: the editor's width minus the host insets. */
  readonly rowWidth = computed<number | null>(() => {
    const w = this.width();
    if (w == null) return null;
    const { left, right } = this.insets();
    return Math.max(0, w - left - right);
  });
  /** Responsiveness tier (the original's `useEditorTier()`). */
  readonly tier = computed<Tier>(() => {
    const w = this.width();
    return w == null ? 'full' : tierForWidth(w);
  });

  /** Measured widths of the bottom row's pieces, per mode (BottomBarProvider's cache). */
  private readonly barCache: Partial<Record<BarMode, BarWidths>> = {};
  /** Bumped whenever a measurement changes, so the mode is re-picked. */
  private readonly barVersion = signal(0);

  /** The bottom row's mode (the original's `useBottomBar().mode`). */
  readonly barMode = computed<BarMode>(() => {
    this.barVersion();
    const width = this.rowWidth();
    const floor: BarMode = atLeast(this.tier(), 'dense') ? 'dense' : 'full';
    return width == null ? floor : pickBarMode(this.barCache, width, floor);
  });
  /** The pieces' widths as measured in the current mode. */
  readonly barWidths = computed<BarWidths>(() => {
    this.barVersion();
    return { ...(this.barCache[this.barMode()] ?? {}) };
  });

  reportBar(part: BarPart, mode: BarMode, w: number): void {
    const entry = (this.barCache[mode] ??= {});
    if (entry[part] != null && Math.abs(entry[part]! - w) < 1) return;
    entry[part] = w;
    this.barVersion.update((v) => v + 1);
  }

  feature(name: keyof SldEditorFeatures): boolean {
    return this.config().features[name];
  }

  /** Whether a tool is offered by this editor (config `tools` + features). */
  toolEnabled(tool: ToolId): boolean {
    const cfg = this.config();
    if (!cfg.tools.includes(tool)) return false;
    if (!cfg.features.annotations && ['text', 'rect', 'ellipse', 'line', 'table'].includes(tool)) {
      return false;
    }
    return true;
  }
}
