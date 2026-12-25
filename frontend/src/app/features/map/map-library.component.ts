import { ChangeDetectionStrategy, Component, DestroyRef, effect, inject, untracked } from '@angular/core';
import { DEFAULT_CONFIG, SLD_EDITOR_STORE, SldEditorContext, SldI18n, SldLibraryPopover, createEditorStore, getLibraryEntry, mergeConfig } from 'ngx-sldeditor';

import { EquipmentCatalogue } from '../../core/equipment-catalogue';
import { TOOLS, ToolDef } from '../../core/symbols';
import { WorkspaceStore } from '../../core/workspace.store';
import { EDITOR_CONFIG } from '../sld/sld-view.component';

/** Builder defaults for tools the utility's own networks rarely use (see FALLBACK_DEFAULTS in builder.py). */
const FALLBACK: Record<string, string> = { overhead: '3P_11KV_DOG_AL', dt3p: '3P_11/0.415KV_400KVA' };

/** Library symbol -> map tool that places that device on the map. The others are drawing-only on the map. */
export const MAP_TOOL_OF_KIND: Readonly<Record<string, string>> = {
  'grid-source': 'grid',
  breaker: 'breaker',
  'load-switch': 'switch',
  disconnector: 'switch',
  'fuse-switch-disconnector': 'switch',
  fuse: 'fuse',
  recloser: 'recloser',
  sectionalizer: 'sectionalizer',
  'voltage-regulator': 'regulator',
  'transformer-2w': 'dt3p',
  autotransformer: 'regulator',
  'shunt-capacitor': 'capacitor',
  load: 'load',
  busbar: 'bus',
};

/**
 * The map's Library (left drawer, opened by the toolbar's Place tool): exactly the Schematic view's library — the
 * SLD editor's own panel (`SldLibraryPopover`, docked) with the same configuration (`EDITOR_CONFIG`: categories,
 * hidden kinds, note), over a private editor store. Picking a symbol arms the map tool that places that device
 * (`MAP_TOOL_OF_KIND`), with the library equipment chosen for that tool (changeable afterwards in Properties);
 * a symbol with no network device on the map (CT, PT, relays, earthing …) says so.
 */
@Component({
  selector: 'app-map-library',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [SldLibraryPopover],
  providers: [SldEditorContext, { provide: SLD_EDITOR_STORE, useFactory: () => createEditorStore() }],
  template: `
    <div class="ole-root lib">
      <sld-library-popover [docked]="true" />
    </div>
  `,
  styles: `
    :host { display: flex; flex-direction: column; min-height: 0; flex: 1; }
    .lib { flex: 1; min-height: 0; display: flex; flex-direction: column; background: #fff; }
    .lib > * { flex: 1; min-height: 0; }
  `,
})
export class MapLibraryComponent {
  protected readonly store = inject(WorkspaceStore);
  private readonly catalogue = inject(EquipmentCatalogue);
  private readonly lib = inject(SLD_EDITOR_STORE);
  private readonly i18n = inject(SldI18n);

  constructor() {
    // the same source and configuration as the Schematic view's library
    inject(SldEditorContext).config.set(mergeConfig(DEFAULT_CONFIG, EDITOR_CONFIG));
    let last: string | null = null;
    const off = this.lib.subscribe((s) => {
      const kind = s.activeTool === 'place' ? s.placeKind : null;
      if (kind === last) return;
      last = kind;
      if (!kind) return;
      const tool = TOOLS.find((t) => t.id === MAP_TOOL_OF_KIND[kind]);
      if (tool) {
        this.arm(tool);
        return;
      }
      const name = this.i18n.lib(`${kind}.name`, getLibraryEntry(kind)?.name ?? kind); // English, as in the list
      this.store.notify(`${name} is drawing only: place it in the single-line diagram (Schematic)`, 'info');
      queueMicrotask(() => s.setActiveTool('select'));
    });
    inject(DestroyRef).onDestroy(off);
    // the map tool ended (Esc, another tool): the library shows nothing armed
    effect(() => {
      const tool = this.store.activeTool();
      untracked(() => {
        const s = this.lib.getState();
        const armedKind = s.activeTool === 'place' ? s.placeKind : null;
        if (armedKind && MAP_TOOL_OF_KIND[armedKind] !== tool?.id) {
          last = null;
          s.setActiveTool('select');
        }
      });
    });
    for (const t of TOOLS) void this.load(t);
  }

  private arm(tool: ToolDef): void {
    this.store.mapPan.set(false);
    this.store.mapPlacing.set(true);
    if (this.store.activeTool()?.id !== tool.id) this.store.selectTool(tool);
  }

  /** Pre-select a library item for tools without a learned default (not saved as a choice). */
  private async load(tool: ToolDef): Promise<void> {
    const type = tool.equipmentType;
    if (!type || this.catalogue.loaded(type)) return;
    await this.catalogue.load(type);
    for (const t of TOOLS) {
      if (t.equipmentType !== type || this.store.equipmentFor(t)) continue;
      const items = this.catalogue.list(t.equipmentType).filter((e) => !t.phases || !e.phases || e.phases === t.phases);
      const preferred = items.find((e) => e.id === FALLBACK[t.id]) ?? items[0];
      if (preferred) this.store.setEquipment(t, preferred.id, false);
    }
  }
}
