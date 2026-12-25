import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, computed, inject, signal } from '@angular/core';
import { ChevronDown, Download, Hand, MousePointer2, Shapes, Spline, Undo2, CircleDot, Minus } from 'lucide';
import { SldToolbarButton, SldUpwardPopover, popoverItemClass } from 'ngx-sldeditor';

import { TOOLS, ToolDef } from '../../core/symbols';
import { WorkspaceStore } from '../../core/workspace.store';

type MapTool = 'select' | 'pan' | 'busbar' | 'junction' | 'place' | 'wire';

const TOOL_OF: Partial<Record<MapTool, string>> = { busbar: 'bus', junction: 'node', wire: 'cable' };
const HOTKEYS: Record<string, MapTool> = { v: 'select', h: 'pan', b: 'busbar', j: 'junction', p: 'place', w: 'wire' };

/**
 * The map's bottom toolbar: the same toolbar as the single-line diagram's (built from the SLD editor's own
 * `SldToolbarButton` / `SldUpwardPopover`, same order, labels, hotkeys and hint pill), with each tool doing its map
 * equivalent — Select picks devices, Pan only moves the map, Busbar / Junction add a bus / node, Place opens the
 * Library in the left drawer (switchgear, transformers, loads, substation, line types), Wire draws a 3-phase cable;
 * Export saves the map image or the feeder's GeoJSON; Undo reverts the last network change. Draw and Layout of the
 * SLD (annotations, automatic layout) have no meaning on a geographic map and are not offered.
 */
@Component({
  selector: 'app-map-toolbar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '[class.folded]': 'store.toolbarCollapsed()' },
  imports: [SldToolbarButton, SldUpwardPopover],
  template: `
    @if (store.toolbarCollapsed()) {
      <button type="button" class="tools-chip" title="Show the toolbar" aria-label="Show the toolbar" data-testid="toolbar-chip"
        (click)="store.toggleToolbar()">
        <svg viewBox="0 0 24 24"><path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z" /></svg>
        <span>Tools</span><svg viewBox="0 0 24 24" class="up"><path d="M6 15l6-6 6 6" /></svg>
      </button>
    } @else {
    <div class="ole-root column">
      @if (hint(); as h) {
        <div class="ole-glass pointer-events-none flex items-center gap-2 rounded-full border border-border px-3 py-1 text-xs text-muted-foreground shadow-sm"
          data-sld-tool-hint>
          <span>{{ h }}</span><span class="text-muted-foreground/70">· Esc to stop</span>
        </div>
      }
      <div class="ole-glass pointer-events-auto flex flex-row items-center rounded-2xl border border-border shadow-sm gap-0.5 p-1.5"
        role="toolbar" aria-label="Network tools">
        <span class="contents" data-tool="select"><sld-toolbar-button [icon]="MousePointer2" label="Select" hotkey="V"
          description="Click a device to see its properties" [iconOnly]="true" [active]="current() === 'select'" (press)="use('select')" /></span>
        <span class="contents" data-tool="pan"><sld-toolbar-button [icon]="Hand" label="Pan" hotkey="H"
          description="Drag to move the map; clicks select nothing" [iconOnly]="true" [active]="current() === 'pan'" (press)="use('pan')" /></span>
        <div aria-hidden="true" class="mx-1 h-5 w-px bg-border"></div>
        <span class="contents" data-tool="busbar"><sld-toolbar-button [icon]="Minus" label="Busbar" [iconOnly]="compact()" hotkey="B"
          description="Click on the map to add a bus node" [active]="current() === 'busbar'" (press)="use('busbar')" /></span>
        <span class="contents" data-tool="junction"><sld-toolbar-button [icon]="CircleDot" label="Junction" hotkey="J" [iconOnly]="true"
          description="Click on the map to add a node" [active]="current() === 'junction'" (press)="use('junction')" /></span>
        <span class="contents" data-tool="place"><sld-toolbar-button [icon]="Shapes" label="Place" [iconOnly]="compact()" hotkey="P"
          description="Pick a device, line or substation in the Library (left)" [active]="current() === 'place'" (press)="use('place')" /></span>
        <span class="contents" data-tool="wire"><sld-toolbar-button [icon]="Spline" label="Wire" [iconOnly]="compact()" hotkey="W"
          description="Draw a 3-phase cable: click a start node, then the end point" [active]="current() === 'wire'" (press)="use('wire')" /></span>
        <div aria-hidden="true" class="mx-1 h-5 w-px bg-border"></div>
        <sld-upward-popover [open]="exportOpen()" (openChange)="exportOpen.set($event)" data-tool="export">
          <sld-toolbar-button trigger [icon]="Download" label="Export" [iconOnly]="compact()" description="Map image, GeoJSON or .nahb network file; import a .nahb file" [hasMenu]="true"
            [expanded]="exportOpen()" [suppressTooltip]="exportOpen()" (press)="exportOpen.set(!exportOpen())" />
          <button type="button" role="menuitem" [class]="item" (click)="exportPng()">
            <svg viewBox="0 0 24 24" class="mi"><rect x="3" y="3" width="18" height="18" rx="2" /><circle cx="9" cy="9" r="2" /><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21" /></svg>
            <span class="flex-1">Map image (PNG)</span>
          </button>
          <button type="button" role="menuitem" [class]="item" [disabled]="!scope()" (click)="exportGeojson()">
            <svg viewBox="0 0 24 24" class="mi"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><path d="M14 2v6h6" /></svg>
            <span class="flex flex-1 flex-col items-start"><span>GeoJSON</span><small class="scope">{{ scope() }}</small></span>
          </button>
          <button type="button" role="menuitem" [class]="item" [disabled]="!scope()" data-testid="export-nahb" (click)="exportNahb()">
            <svg viewBox="0 0 24 24" class="mi"><path d="M21 8v13H3V8" /><path d="M1 3h22v5H1z" /><path d="M10 12h4" /></svg>
            <span class="flex flex-1 flex-col items-start"><span>Network file (.nahb)</span><small class="scope">{{ scope() }}</small></span>
          </button>
          <div class="msep" role="separator"></div>
          <button type="button" role="menuitem" [class]="item" data-testid="import-nahb" (click)="nahbInput.click()">
            <svg viewBox="0 0 24 24" class="mi"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="M7 10l5 5 5-5" /><path d="M12 15V3" /></svg>
            <span class="flex-1">Import a .nahb file...</span>
          </button>
        </sld-upward-popover>
        <input #nahbInput type="file" accept=".nahb" hidden (change)="importNahb(nahbInput)" />
        <span class="contents" data-testid="map-undo"><sld-toolbar-button [icon]="Undo2" label="Undo" [iconOnly]="compact()" hotkey="⌘Z"
          description="Undo the last network change" [disabled]="!store.activeFeeder()" (press)="store.undo()" /></span>
        <div aria-hidden="true" class="mx-1 h-5 w-px bg-border"></div>
        <span class="contents" data-testid="toolbar-collapse"><sld-toolbar-button [icon]="ChevronDown" label="Hide the toolbar"
          description="Fold it into a chip at the bottom" [iconOnly]="true" (press)="store.toggleToolbar()" /></span>
      </div>
    </div>
    }
  `,
  styles: `
    /* centred on the whole map: two equal side columns around the bar. Only when the map is too narrow for that, the
       right column keeps the view bar's room (bottom-right) and the left one gives way, so the bar moves left */
    :host { position: absolute; left: 0; right: 0; bottom: 26px; z-index: 6; display: grid;
      grid-template-columns: minmax(0, 1fr) auto minmax(var(--view-bar-room, 336px), 1fr); pointer-events: none; }
    :host > .column { grid-column: 2; }
    /* folded into the Tools chip: centred on the whole map */
    :host(.folded) { display: flex; justify-content: flex-start; }
    /* centred on the map; only when the map is narrow (chat open) moved just clear of the zoom bar on the right */
    :host(.folded) .tools-chip { margin-left: calc(min(50%, 100% - 374px) - 48px); }
    /* the editor's toolbar column: hint pill above the bar, 0.75rem from the bottom */
    .column { display: flex; flex-direction: column; align-items: center; gap: 6px; margin-bottom: 12px; background: none; }
    .tools-chip { pointer-events: auto; margin-bottom: 0; display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px;
      border: 1px solid #e3e6ea; border-bottom: 0; border-radius: 10px 10px 0 0; background: #fff; color: #0891b2; cursor: pointer;
      font: inherit; font-size: 12px; font-weight: 600; box-shadow: 0 -2px 10px rgba(20, 30, 40, .12); }
    .tools-chip:hover { background: #ecfeff; }
    .tools-chip svg { width: 15px; height: 15px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .scope { color: var(--muted-foreground, #6b7280); font-size: 11px; }
    .msep { height: 1px; margin: 4px 6px; background: var(--border, #e5e7eb); }
    button[role=menuitem]:disabled { opacity: .45; cursor: default; pointer-events: none; }
    .mi { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
  `,
})
export class MapToolbarComponent {
  protected readonly store = inject(WorkspaceStore);
  protected readonly MousePointer2 = MousePointer2;
  protected readonly Hand = Hand;
  protected readonly Minus = Minus;
  protected readonly CircleDot = CircleDot;
  protected readonly Shapes = Shapes;
  protected readonly Spline = Spline;
  protected readonly Download = Download;
  protected readonly Undo2 = Undo2;
  protected readonly ChevronDown = ChevronDown;
  protected readonly item = popoverItemClass();
  protected readonly exportOpen = signal(false);
  /** Labels off when the map is narrow (chat open, drawer wide), so the bar fits beside the view bar. */
  protected readonly compact = signal(false);

  /** Which toolbar button is on, from the store's map tool state. */
  protected readonly current = computed<MapTool>(() => {
    const tool = this.store.activeTool();
    if (!tool) return this.store.mapPlacing() ? 'place' : this.store.mapPan() ? 'pan' : 'select';
    if (tool.id === 'bus') return 'busbar';
    if (tool.id === 'node') return 'junction';
    if (tool.id === 'cable') return 'wire';
    return 'place';
  });
  protected readonly hint = computed(() => {
    const ss = this.store.placingSubstation();
    if (ss) return `Click on the map where substation ${ss.name} is`;
    const tool = this.store.activeTool();
    if (tool) return `${tool.label}: ${tool.hint}`;
    if (this.store.mapPlacing()) return 'Pick a device, line or substation in the Library on the left';
    return this.store.mapPan() ? 'Drag to move the map' : 'Click a device to see its properties · drag to move the map';
  });

  constructor() {
    const onKey = (e: KeyboardEvent) => {
      if (this.store.view() !== 'geo' || e.ctrlKey || e.metaKey || e.altKey) return;
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
      const tool = HOTKEYS[e.key.toLowerCase()];
      if (tool) {
        e.preventDefault();
        this.use(tool);
      } else if (e.key === 'Escape' && this.store.placingSubstation()) {
        this.store.placingSubstation.set(null);
      } else if (e.key === 'Escape' && this.store.mapPlacing()) {
        this.store.mapPlacing.set(false);
      }
    };
    window.addEventListener('keydown', onKey);
    const host = inject(ElementRef).nativeElement as HTMLElement;
    const ro = new ResizeObserver(() => this.compact.set(host.clientWidth < 760));
    ro.observe(host);
    inject(DestroyRef).onDestroy(() => {
      window.removeEventListener('keydown', onKey);
      ro.disconnect();
    });
  }

  protected use(tool: MapTool): void {
    this.store.mapPan.set(tool === 'pan');
    this.store.mapPlacing.set(tool === 'place');
    const id = TOOL_OF[tool];
    const def: ToolDef | undefined = id ? TOOLS.find((x) => x.id === id) : undefined;
    if (def) {
      if (this.store.activeTool()?.id !== def.id) this.store.selectTool(def);
    } else if (this.store.activeTool()) {
      this.store.selectTool(null);
    }
    if (tool === 'place') this.store.openDrawer('library');
  }

  protected exportPng(): void {
    this.exportOpen.set(false);
    const map = (document.querySelector('.map') as (HTMLElement & { maplibre?: any }) | null)?.maplibre;
    if (!map) return;
    map.once('render', () => {
      map.getCanvas().toBlob((blob: Blob | null) => blob && save(blob, `${this.store.activeFeeder() ?? 'map'}.png`));
    });
    map.triggerRepaint();
  }

  /** What the exports cover: the open feeder, else the ticked ones ("" when nothing). */
  protected readonly scope = computed(() => {
    const active = this.store.activeFeeder();
    if (active) return active;
    const n = this.store.mapSelection().size;
    return n ? `${n} ticked feeder${n > 1 ? 's' : ''}` : '';
  });

  protected exportGeojson(): void {
    this.exportOpen.set(false);
    void this.store.downloadGeojson();
  }

  protected exportNahb(): void {
    this.exportOpen.set(false);
    void this.store.downloadNahb();
  }

  protected importNahb(input: HTMLInputElement): void {
    this.exportOpen.set(false);
    const file = input.files?.[0];
    input.value = ''; // the same file can be chosen again
    if (file) void this.store.importNahbFile(file);
  }
}

function save(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
