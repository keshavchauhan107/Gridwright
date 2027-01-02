import {
  ChangeDetectionStrategy,
  DestroyRef,
  Component,
  ElementRef,
  OnDestroy,
  computed,
  effect,
  forwardRef,
  inject,
  signal,
  untracked,
  viewChild,
} from '@angular/core';
import { firstValueFrom } from 'rxjs';
import {
  LIBRARY,
  SldUpwardPopover,
  popoverItemClass,
  SldEditorComponent,
  fitToWorldRect,
  getViewportApi,
  SldInspectorSection,
  type DiagramFile,
  type SldEditorApi,
  type SldEditorConfigInput,
  SldViewerComponent,
  type SldViewerApi,
} from 'ngx-sldeditor';

import { ApiService } from '../../core/api.service';
import type { SldView } from '../../core/models';
import { WorkspaceStore, findingRefs } from '../../core/workspace.store';
import { SldEquipmentPropertiesComponent, SldSession } from './sld-equipment-properties.component';
import {
  PALETTE_CATEGORIES,
  PALETTE_NOTE,
  deviceOfRef,
  emptyDocument,
  failureOfSave,
  hiddenKindsFor,
  idOfRef,
  idsOfRefs,
  outcomeOfSave,
  parseRef,
  refOfDevice,
  refOfId,
  remapSelection,
} from './sld-document';

type SaveState = 'saved' | 'pending' | 'saving' | 'error';
const SAVE_DELAY_MS = 700;
/** One voice zoom step in the diagram (the editor's own buttons step through fixed levels). */
const DIAGRAM_ZOOM_STEP = 1.4;

/** The editor configuration of the app (docs/sld-document.md; library docs/configuration.md). */
export const EDITOR_CONFIG: SldEditorConfigInput = {
  title: 'Single-line diagram',
  persistence: { enabled: false },
  themeTarget: 'root',
  theme: 'light',
  locale: 'en',
  features: {
    header: false,
    // the library and the properties panel are shown in the app's left drawer, not over the canvas
    floatingPanels: false,
    fileMenu: false,
    undoRedo: false,
    themeToggle: false,
    localeSwitcher: false,
    onboarding: false,
    sheets: false,
    symbolParams: false,
    diagramTypeSwitch: false,
  },
  tools: ['select', 'pan', 'wire', 'busbar', 'junction', 'place', 'text', 'rect', 'line'],
  libraryCategories: [...PALETTE_CATEGORIES],
  hiddenKinds: hiddenKindsFor([...LIBRARY.values()]),
  paletteNote: PALETTE_NOTE,
};

/** What browser tests reach through `app-sld-view .sld-host` (property `sld`). */
export interface SldTestHook {
  api: SldEditorApi;
  store: SldEditorApi['store'];
  feeder: () => string | null;
  saveState: () => SaveState;
  viewers: () => Record<string, SldViewerApi>;
}

/**
 * Single-line diagrams of the feeders ticked for the SLD view (Network hierarchy), one pane each. The active
 * feeder's pane is the editor (`<sld-editor>`, one per page: its store is a singleton); the other ticked feeders
 * are read-only viewers, and clicking one makes that feeder active. Edits autosave to
 * `PUT /feeders/{code}/sld`; when a save changes the network, the editor takes the re-rendered diagram (new items
 * now carry refs) and the map data and properties refresh.
 */
@Component({
  selector: 'app-sld-view',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [SldEditorComponent, SldInspectorSection, SldUpwardPopover, SldEquipmentPropertiesComponent],
  providers: [{ provide: SldSession, useExisting: forwardRef(() => SldViewComponent) }],
  template: `
    @if (!codes().length) {
      <div class="sld-note">Tick feeders in the Network hierarchy (Layers) to draw their single-line diagrams</div>
    } @else {
      <!-- One feeder is open in the editor at a time. Several ticked SLD feeders: a single "SLDs" chip at the left
           edge opens a strip of small previews, one after another; click a preview to open it, × to close it
           (unticks it in the Network hierarchy). -->
      @if (codes().length > 1) {
        @if (store.sldStripOpen()) {
          <aside class="sld-strip" aria-label="Open single-line diagrams" data-testid="sld-strip">
            <header><span>Open SLDs</span>
              <button type="button" class="x" aria-label="Hide" title="Hide" (click)="store.sldStripOpen.set(false)">&times;</button>
            </header>
            <ol>
              @for (c of chips(); track c.code) {
                <li class="feeder-chip" [class.on]="c.code === editing()" [attr.data-feeder]="c.code">
                  <button type="button" class="open" [title]="c.code === editing() ? c.name + ' — open in the editor' : 'Open ' + c.name"
                    [attr.aria-current]="c.code === editing() ? 'page' : null" (click)="activate(c.code)">
                    <!-- a light stand-in picture, not the diagram: drawing every ticked feeder's SLD only for a
                         thumbnail took seconds; the feeder's diagram is loaded when it is opened -->
                    <span class="thumb" data-tip-off aria-hidden="true">
                      <svg viewBox="0 0 120 70">
                        <path class="bus" d="M14 16H106" />
                        <path class="src" d="M60 4v12" />
                        @for (x of c.drops; track $index) {
                          <path class="drop" [attr.d]="'M' + x + ' 16v' + (c.depth + 12)" />
                          <circle class="tx" [attr.cx]="x" [attr.cy]="c.depth + 30" r="4" />
                          <path class="drop" [attr.d]="'M' + x + ' ' + (c.depth + 34) + 'v8'" />
                          <path class="load" [attr.d]="'M' + (x - 3) + ' ' + (c.depth + 42) + 'h6l-3 5z'" />
                        }
                      </svg>
                    </span>
                    <span class="name"><span class="dot" aria-hidden="true"></span>{{ c.name }}</span>
                  </button>
                  <button type="button" class="close" [attr.aria-label]="'Close ' + c.name" title="Close (untick for the SLD)" (click)="close(c.code)">&times;</button>
                </li>
              }
            </ol>
          </aside>
        }
      }
      <div class="panes">
        <section #editorHost class="pane editor-pane sld-host" [attr.data-feeder]="editing()">
          <sld-editor #editor [config]="config()" theme="light" (ready)="onReady($event)"
            (diagramChange)="onChange($event)" (selectionChange)="onSelection($event)">
            <!-- The app's tools at the end of the editor's bottom toolbar (the editor has no top bar here); what is
                 only information (feeder, save state, revision) is in the app's footer status line. -->
            <div sldToolbarEnd class="app-tools" role="group" aria-label="Diagram">
              <span class="sep" aria-hidden="true"></span>
              <!-- One Export menu: the drawing (SVG, PNG, DXF) and the network file (.nahb), like the map toolbar's. -->
              <sld-upward-popover [open]="exportOpen()" (openChange)="exportOpen.set($event)">
                <button trigger type="button" data-testid="sld-export" aria-label="Export" aria-haspopup="menu" [attr.aria-expanded]="exportOpen()"
                  (click)="exportOpen.set(!exportOpen())" title="Export the drawing (SVG, PNG, DXF) or the network file (.nahb); import a .nahb file">
                  <svg viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="M7 10l5 5 5-5" /><path d="M12 15V3" /></svg><span>Export</span>
                </button>
                <button type="button" role="menuitem" [class]="menuItem" data-testid="export-svg" [disabled]="!editing()" (click)="exportDrawing('svg')">
                  <svg viewBox="0 0 24 24" class="mi"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" /><path d="M14 2v6h6" /><path d="M9 13h6M9 17h4" /></svg>
                  <span class="flex-1">SVG</span>
                </button>
                <button type="button" role="menuitem" [class]="menuItem" data-testid="export-png" [disabled]="!editing()" (click)="exportDrawing('png')">
                  <svg viewBox="0 0 24 24" class="mi"><rect x="3" y="3" width="18" height="18" rx="2" /><circle cx="9" cy="9" r="2" /><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21" /></svg>
                  <span class="flex-1">PNG (2×)</span>
                </button>
                <button type="button" role="menuitem" [class]="menuItem" data-testid="export-dxf" [disabled]="!editing()" (click)="exportDrawing('dxf')">
                  <svg viewBox="0 0 24 24" class="mi"><path d="M21 8 12 3 3 8v8l9 5 9-5z" /><path d="m3 8 9 5 9-5M12 13v8" /></svg>
                  <span class="flex-1">DXF</span>
                </button>
                <div class="msep" role="separator"></div>
                <button type="button" role="menuitem" [class]="menuItem" data-testid="export-nahb" [disabled]="!store.exportFeeders().length"
                  (click)="exportOpen.set(false); store.downloadNahb()">
                  <svg viewBox="0 0 24 24" class="mi"><path d="M21 8v13H3V8" /><path d="M1 3h22v5H1z" /><path d="M10 12h4" /></svg>
                  <span class="flex flex-1 flex-col items-start"><span>Network file (.nahb)</span><small class="nahb-scope">{{ exportScope() }}</small></span>
                </button>
                <div class="msep" role="separator"></div>
                <button type="button" role="menuitem" [class]="menuItem" data-testid="import-nahb" (click)="exportOpen.set(false); nahbInput.click()">
                  <svg viewBox="0 0 24 24" class="mi"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><path d="M17 8l-5-5-5 5" /><path d="M12 3v12" /></svg>
                  <span class="flex-1">Import a .nahb file...</span>
                </button>
              </sld-upward-popover>
              <input #nahbInput type="file" accept=".nahb" hidden (change)="importNahb(nahbInput)" />
              <button type="button" data-testid="sld-undo" aria-label="Undo" [disabled]="!editing()" (click)="undo()"
                title="Undo: the last drawing edit, or (when the drawing has none) the last network change">
                <svg viewBox="0 0 24 24"><path d="M9 14L4 9l5-5" /><path d="M4 9h10a6 6 0 0 1 0 12h-3" /></svg><span>Undo</span>
              </button>
              <button type="button" data-testid="sld-auto-layout" aria-label="Auto layout" [disabled]="!editing() || loading()" (click)="relayout()"
                title="Lay the active feeder's diagram out automatically">
                <svg viewBox="0 0 24 24"><path d="M15 4V2M15 16v-2M8 9h2M20 9h2M17.8 11.8 19 13M15 9h.01M17.8 6.2 19 5M3 21l9-9M12.2 6.2 11 5" /></svg><span>Auto layout</span>
              </button>
              <span class="sep" aria-hidden="true"></span>
              <button type="button" class="icon" data-testid="toolbar-collapse" title="Hide the toolbar — fold it into a chip at the bottom"
                aria-label="Hide the toolbar" (click)="store.toggleToolbar()">
                <svg viewBox="0 0 24 24"><path d="M6 9l6 6 6-6" /></svg>
              </button>
            </div>
            <ng-template sldInspectorSection let-element>
              @if (editing(); as code) {
                <app-sld-equipment-properties [element]="element" [feeder]="code" />
              }
            </ng-template>
          </sld-editor>
          @if (store.toolbarCollapsed()) {
            <button type="button" class="tools-chip" title="Show the toolbar" aria-label="Show the toolbar" data-testid="toolbar-chip"
              (click)="store.toggleToolbar()">
              <svg viewBox="0 0 24 24"><path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.5 2.5-2.4-.6-.6-2.4z" /></svg>
              <span>Tools</span><svg viewBox="0 0 24 24"><path d="M6 15l6-6 6 6" /></svg>
            </button>
          }
          @if (problems().length) {
            <div class="sld-problems" role="alert" data-testid="sld-problems">
              <strong>The diagram was not saved:</strong>
              <ul>@for (p of problems(); track $index) { <li>{{ p }}</li> }</ul>
              <span>Your drawing is kept. Fix it and it saves again.</span>
              <button type="button" (click)="problems.set([])" aria-label="Dismiss">&times;</button>
            </div>
          }
          @if (loading() && !loaded()) {
            <div class="sld-note" role="status"><span class="spinner"></span>Drawing the single-line diagram of {{ editing() }}…</div>
          }
        </section>
      </div>
    }
  `,
  styles: `
    /* The editor fills the whole view; its floating bars are kept clear of the map view's floating chrome, which
       stays on top in the Schematic view, through the editor's host-inset contract (--ole-*-inset):
       the search + Map/Schematic switch (top-left, 48px high at 10px) and the tool column (right, 46px wide at 10px).
       The editor's top-left bar goes below the search, its right panel and view toolbar left of the tool column. */
    :host { position: absolute; inset: 0 0 26px 0; z-index: 1; display: flex; flex-direction: column; background: #e8ecf1; }
    .panes { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(0, 1fr); }
    .pane { position: relative; min-width: 0; min-height: 0; }
    .editor-pane { display: flex; container: diagram / inline-size; --ole-top-inset: 58px; --ole-right-inset: 56px; }
    .editor-pane > sld-editor { flex: 1; min-width: 0; height: 100%; }
    /* the "SLDs" chip at the left edge, below the search; the strip of previews opens beside it */
    .sld-chip { position: absolute; z-index: 30; left: 0; top: 72px; display: flex; flex-direction: column; align-items: center; gap: 6px;
      padding: 10px 7px; border: 1px solid #e3e6ea; border-left: 0; border-radius: 0 10px 10px 0; background: #fff; color: #0891b2;
      cursor: pointer; font: inherit; font-size: 12px; font-weight: 600; box-shadow: 2px 2px 10px rgba(20, 30, 40, .12); }
    .sld-chip:hover, .sld-chip.on { background: #ecfeff; }
    .sld-chip span { writing-mode: vertical-rl; transform: rotate(180deg); letter-spacing: .03em; }
    .sld-chip b { min-width: 18px; height: 18px; padding: 0 4px; border-radius: 9px; background: #0891b2; color: #fff; font-size: 11px;
      display: grid; place-items: center; }
    .sld-chip svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .sld-strip { position: absolute; z-index: 31; left: 46px; top: 72px; bottom: 60px; width: 230px; display: flex; flex-direction: column;
      background: #fff; border: 1px solid #e3e6ea; border-radius: 12px; box-shadow: 0 8px 24px rgba(20, 30, 40, .16); overflow: hidden; }
    .sld-strip header { display: flex; align-items: center; justify-content: space-between; padding: 8px 8px 8px 12px; font-size: 12px;
      font-weight: 600; color: #4a5361; border-bottom: 1px solid #eef0f3; }
    .sld-strip .x { width: 24px; height: 24px; border: 0; border-radius: 50%; background: none; color: #6b7280; cursor: pointer; font-size: 16px; }
    .sld-strip .x:hover { background: #f1f3f5; }
    .sld-strip ol { flex: 1; min-height: 0; overflow-y: auto; list-style: none; margin: 0; padding: 8px; display: flex; flex-direction: column; gap: 8px; }
    .feeder-chip { position: relative; flex: none; border: 1.5px solid #e3e6ea; border-radius: 10px; background: #fff; overflow: hidden; }
    .feeder-chip:hover { border-color: #b8c4d0; }
    .feeder-chip.on { border-color: #0891b2; box-shadow: 0 0 0 2px rgba(8, 145, 178, .15); }
    .feeder-chip .open { display: flex; flex-direction: column; width: 100%; padding: 0; border: 0; background: none; cursor: pointer; font: inherit; text-align: left; }
    .feeder-chip .thumb { position: relative; display: grid; place-items: center; height: 84px; background: #f8fafc; pointer-events: none; }
    .feeder-chip .thumb svg { width: 78%; height: 78%; fill: none; stroke: #94a3b8; stroke-width: 1.6; stroke-linecap: round; }
    .feeder-chip .thumb .bus { stroke: #475569; stroke-width: 3; }
    .feeder-chip .thumb .src { stroke: #475569; }
    .feeder-chip .thumb .tx { fill: #fff; }
    .feeder-chip .thumb .load { fill: #94a3b8; stroke: none; }
    .feeder-chip.on .thumb svg { stroke: #0891b2; }
    .feeder-chip.on .thumb .bus, .feeder-chip.on .thumb .src { stroke: #0e7490; }
    .feeder-chip.on .thumb .load { fill: #0891b2; }
    .feeder-chip .name { display: flex; align-items: center; gap: 7px; padding: 6px 30px 6px 10px; font-size: 12px; color: #1f2a37;
      border-top: 1px solid #eef0f3; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .feeder-chip.on .name { background: #0891b2; color: #fff; border-top-color: #0891b2; }
    .feeder-chip .dot { width: 7px; height: 7px; border-radius: 50%; background: #adb5bd; flex: none; }
    .feeder-chip.on .dot { background: #fff; }
    .feeder-chip .close { position: absolute; right: 4px; bottom: 3px; width: 22px; height: 22px; border: 0; border-radius: 50%; background: none;
      color: #6b7280; cursor: pointer; font-size: 15px; line-height: 1; }
    .feeder-chip .close:hover { background: rgba(0, 0, 0, .08); color: #1f2a37; }
    .feeder-chip.on .close { color: rgba(255, 255, 255, .85); }
    .feeder-chip.on .close:hover { background: rgba(255, 255, 255, .2); color: #fff; }

    /* App tools inside the editor's bottom toolbar (.ole-root): the toolbar buttons' own scale and tokens. */
    .app-tools { display: flex; align-items: center; gap: 2px; font-size: 12px; line-height: 1; white-space: nowrap; }
    .app-tools .sep { width: 1px; height: 20px; margin: 0 4px; background: var(--border); }
    .app-tools button { display: inline-flex; align-items: center; gap: 6px; height: 36px; padding: 0 10px; border: 0;
      border-radius: calc(var(--radius) - 2px); background: transparent; color: var(--foreground); font: inherit; font-size: 13px;
      font-weight: 500; cursor: pointer; transition: background-color .15s; }
    .app-tools button:hover:not(:disabled) { background: var(--accent); color: var(--accent-foreground); }
    .app-tools button:disabled { opacity: .5; pointer-events: none; }
    .nahb-scope { color: var(--muted-foreground, #6b7280); font-size: 11px; }
    .msep { height: 1px; margin: 4px 6px; background: var(--border, #e5e7eb); }
    .mi { width: 16px; height: 16px; flex: none; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    /* menu items in the toolbar's popover are rows, not toolbar buttons */
    .app-tools button[role=menuitem] { display: flex; width: 100%; height: auto; padding: 6px 8px; white-space: nowrap; }
    .app-tools button.icon { padding: 0 8px; }
    @container diagram (max-width: 810px) {
      .app-tools button:not([role=menuitem]) { width: 36px; padding: 0; justify-content: center; }
      .app-tools button:not([role=menuitem]) > span { display: none; }
      .app-tools .sep { display: none; }
    }
    .tools-chip { position: absolute; z-index: 25; left: clamp(60px, 100% - 424px, 50%); bottom: 0; transform: translateX(-50%); display: inline-flex; align-items: center;
      gap: 6px; padding: 6px 12px; border: 1px solid #e3e6ea; border-bottom: 0; border-radius: 10px 10px 0 0; background: #fff; color: #0891b2;
      cursor: pointer; font: inherit; font-size: 12px; font-weight: 600; box-shadow: 0 -2px 10px rgba(20, 30, 40, .12); }
    .tools-chip:hover { background: #ecfeff; }
    .tools-chip svg { width: 15px; height: 15px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .app-tools svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }

    .sld-problems { position: absolute; z-index: 25; top: 70px; left: 50%; transform: translateX(-50%); width: min(520px, calc(100% - 140px));
      padding: 8px 32px 8px 12px; border: 1px solid #f5c2c7; background: #fff5f5; border-radius: 8px; font-size: 12.5px; color: #842029;
      box-shadow: 0 4px 14px rgba(20,30,40,.1); }
    .sld-problems ul { margin: 4px 0; padding-left: 18px; }
    .sld-problems button { position: absolute; top: 4px; right: 6px; border: 0; background: none; font-size: 18px; cursor: pointer; color: inherit; }
    .sld-note { position: absolute; top: 45%; left: 50%; transform: translate(-50%, -50%); background: #fff; border: 1px solid #e3e6ea; border-radius: 8px;
      padding: 10px 16px; font-size: 13px; color: #4a5361; z-index: 30; display: flex; gap: 8px; align-items: center; box-shadow: 0 4px 14px rgba(20,30,40,.1); }
    .sld-note.small { position: static; transform: none; margin: auto; box-shadow: none; border: 0; }
    .spinner { width: 14px; height: 14px; border: 2px solid #c5e7ef; border-top-color: #0891b2; border-radius: 50%; animation: spin 0.8s linear infinite; }
    @keyframes spin { to { transform: rotate(360deg); } }
  `,
})
export class SldViewComponent implements SldSession, OnDestroy {
  protected readonly store = inject(WorkspaceStore);
  private readonly http = inject(ApiService);
  private readonly editorHost = viewChild<ElementRef<HTMLElement>>('editorHost');
  private readonly editorRef = viewChild<SldEditorComponent>('editor');
  private offTool: (() => void) | null = null;
  /** The editor's configuration; the bottom toolbar and its hint fold away into the "Tools" chip. */
  protected readonly config = computed<SldEditorConfigInput>(() => {
    const open = !this.store.toolbarCollapsed();
    return { ...EDITOR_CONFIG, features: { ...EDITOR_CONFIG.features, toolRail: open, statusBar: open } };
  });

  /** Feeders ticked for the SLD view, in the order they were ticked. */
  protected readonly codes = computed(() => [...this.store.sldSelection()]);
  /** The feeder in the editor: the active feeder when it is ticked, else the first ticked one. */
  protected readonly editing = computed<string | null>(() => {
    const codes = this.codes();
    const active = this.store.activeFeeder();
    return active && codes.includes(active) ? active : (codes[0] ?? null);
  });
  /** Server state per feeder: revision and the last known document. */
  protected readonly views = signal<ReadonlyMap<string, SldView>>(new Map());
  /** The Export menu in the bottom toolbar: drawing (SVG/PNG/DXF) and network file (.nahb). */
  protected readonly exportOpen = signal(false);
  protected readonly menuItem = popoverItemClass();
  protected readonly exportScope = computed(() => {
    const codes = this.store.exportFeeders();
    return codes.length === 1 ? codes[0] : `${codes.length} feeders`;
  });

  /** Download the drawing in the editor, named after its feeder. */
  protected exportDrawing(kind: 'svg' | 'png' | 'dxf'): void {
    this.exportOpen.set(false);
    const api = this.api;
    if (!api) return;
    const name = `${(this.editing() ?? 'diagram').replace(/[\\/:*?"<>|]+/g, '_')}-sld.${kind}`;
    if (kind === 'svg') api.downloadSvg(name);
    else if (kind === 'png') api.downloadPng(name, 2);
    else api.downloadDxf(name);
  }

  protected importNahb(input: HTMLInputElement): void {
    const file = input.files?.[0];
    input.value = '';
    if (file) void this.store.importNahbFile(file);
  }
  /** One chip per ticked SLD feeder: its name from the hierarchy, its code as the tooltip. */
  protected readonly chips = computed(() => {
    const names = new Map(this.store.feeders().map((f) => [f.code, f.name] as const));
    return this.codes().map((code) => ({ code, name: names.get(code) ?? code, ...thumbShape(code) }));
  });
  protected readonly loading = signal(false);
  /** The editor holds the editing feeder's document (not the empty placeholder). */
  protected readonly loaded = signal(false);
  protected readonly save = signal<SaveState>('saved');
  protected readonly problems = signal<string[]>([]);
  protected readonly saveLabel = computed(() => {
    switch (this.save()) {
      case 'pending': return 'Unsaved changes';
      case 'saving': return 'Saving…';
      case 'error': return 'Not saved';
      default: {
        const code = this.editing();
        const v = code ? this.views().get(code) : null;
        return v ? `Saved · revision ${v.revision}` : '';
      }
    }
  });

  private api: SldEditorApi | null = null;
  private readonly viewerApis = new Map<string, SldViewerApi>();
  /** Feeder whose document is in the editor, and that document's revision: what an edit of it is based on. */
  private inEditor: string | null = null;
  private base = 0;
  /** Set while the component itself writes into the editor (its diagramChange is not a user edit). */
  private applying = false;
  private dirty = false;
  private saving: Promise<void> | null = null;
  private saveTimer: ReturnType<typeof setTimeout> | null = null;
  private syncingSelection = false;
  private loadedVersion = -1;
  private loadRequest = 0;
  private focusPending: string | null = null;
  /** Elements to select and frame once the diagram that draws them is in the editor. */
  private outlineLater: { ids: string[]; quiet?: boolean } | null = null;
  private readonly inflight = new Map<string, Promise<SldView | null>>();
  private destroyed = false;

  private readonly focusSub = this.store.sldFocus.subscribe((code) => {
    if (code === this.inEditor && this.loaded()) this.api?.fit();
    else if (this.viewerApis.has(code)) this.viewerApis.get(code)!.fit();
    else this.focusPending = code;
  });

  constructor() {
    // a validation finding clicked while the SLD is shown: select and frame what it names in the diagram
    const offFindings = this.store.mapCommands.subscribe((cmd) => {
      if (this.store.view() !== 'schematic') return;
      if (cmd.kind === 'highlight') this.showRefs(findingRefs(cmd.ids), cmd.quiet);
      else if (cmd.kind === 'zoom') this.zoomDiagram(cmd.step, cmd.level);
      else if (cmd.kind === 'clear_selection') this.clearEditorSelection();
    });
    inject(DestroyRef).onDestroy(() => offFindings.unsubscribe());
    this.store.pictures.schematic = async (px) => (this.current() ? ((await this.api?.picture(px)) ?? null) : null);
    inject(DestroyRef).onDestroy(() => delete this.store.pictures.schematic);
    this.outlineLater = this.store.outlineWaiting; // named while this component was still being loaded
    this.store.outlineWaiting = null;
    // Information only (feeder, save state, revision) goes to the app's footer status line.
    effect(() => this.store.sldStatus.set({ feeder: this.editing(), state: this.save(), label: this.saveLabel() }));
    inject(DestroyRef).onDestroy(() => {
      this.store.sldStatus.set(null);
      this.store.sldEditorInjector.set(null);
      this.store.sldHasSelection.set(false);
      this.store.sldSelected.set([]);
      this.store.sldPlacing.set(false);
      this.offTool?.();
    });
    // Load the feeder in the editor only (the others are names in the "SLDs" strip until opened); reload when the
    // network changed elsewhere (sldVersion).
    effect(() => {
      const code = this.editing();
      const codes = code ? [code] : [];
      const version = this.store.sldVersion();
      untracked(() => void this.load(codes, version));
    });
    // The feeder in the editor is the active one: tools, properties and commands act on it.
    effect(() => {
      const code = this.editing();
      untracked(() => {
        if (code && this.store.activeFeeder() !== code) {
          this.store.selected.set(null);
          this.store.setActiveFeeder(code);
        }
        if (this.api) void this.switchTo(code);
      });
    });
    // Selection made elsewhere (map, findings, chat) selects the symbol drawing it.
    effect(() => {
      const sel = this.store.selected();
      this.views();
      untracked(() => this.selectInEditor(sel));
    });
    // Network tools of the map rail have no meaning on the diagram: the palette places devices here.
    effect(() => {
      const tool = this.store.activeTool();
      if (tool && tool.behaviour !== 'substation') {
        untracked(() => {
          this.store.activeTool.set(null);
          this.store.notify('In the single-line diagram, place devices from the palette on the left and wire them up', 'info');
        });
      }
    });
  }

  ngOnDestroy(): void {
    this.destroyed = true;
    this.focusSub.unsubscribe();
    if (this.dirty) void this.flush();
    if (this.saveTimer) clearTimeout(this.saveTimer);
  }

  // ------------------------------------------------------------------ editor and viewers
  protected onReady(api: SldEditorApi): void {
    this.api = api;
    // the drawer shows the editor's library and properties panels (rendered with the editor's injector)
    this.store.sldEditorInjector.set(this.editorRef()?.injector ?? null);
    this.offTool?.();
    let lastTool = api.store.getState().activeTool;
    this.offTool = api.store.subscribe((s) => {
      if (s.activeTool === lastTool) return;
      lastTool = s.activeTool;
      this.store.sldPlacing.set(s.activeTool === 'place');
      if (s.activeTool === 'place') this.store.openDrawer('library');
    });
    const host = this.editorHost()?.nativeElement as (HTMLElement & { sld?: SldTestHook }) | undefined;
    if (host) {
      host.sld = {
        api,
        store: api.store,
        feeder: () => this.inEditor,
        saveState: () => this.save(),
        viewers: () => Object.fromEntries(this.viewerApis),
      };
    }
    this.inEditor = null;
    void this.switchTo(this.editing());
  }

  protected onViewerReady(code: string, api: SldViewerApi): void {
    this.viewerApis.set(code, api);
    if (this.focusPending === code) {
      this.focusPending = null;
      api.fit();
    }
  }

  protected viewer(code: string): SldViewerApi | undefined {
    return this.viewerApis.get(code);
  }

  /** Close a feeder's chip: untick it for the SLD view (the next one opens if it was the open one). */
  protected close(code: string): void {
    if (code === this.editing()) {
      const rest = this.codes().filter((c) => c !== code);
      if (rest.length) this.activate(rest[0]);
    }
    this.store.setSelected('schematic', [code], false);
  }

  /** Open a feeder in the editor (a chip). */
  protected activate(code: string): void {
    if (code === this.editing()) return;
    this.store.selected.set(null);
    this.store.setActiveFeeder(code);
  }

  /** Put the editing feeder's document into the editor (saving the previous feeder first). */
  private async switchTo(code: string | null): Promise<void> {
    if (!this.api || code === this.inEditor) return;
    await this.flush();
    if (code !== this.editing()) return; // a newer switch won
    this.inEditor = code;
    if (code) this.viewerApis.delete(code); // its viewer pane is gone
    const view = code ? this.views().get(code) : null;
    this.base = view?.revision ?? 0;
    this.put(view?.diagram ?? emptyDocument(code ?? ''), { fit: true });
    this.loaded.set(!!view);
    this.save.set('saved');
    this.problems.set([]);
    this.showOutline();
  }

  /** Write a document into the editor (not a user edit). `keep` keeps the viewport and remaps the selection. */
  private put(doc: DiagramFile, opts: { fit: boolean; keepSelection?: boolean }): void {
    const api = this.api;
    if (!api) return;
    const before = api.getDiagram();
    const selection = opts.keepSelection ? api.getSelection() : [];
    this.applying = true;
    try {
      api.setDiagram(doc, { fit: opts.fit });
      this.dirty = false;
      if (selection.length) {
        const next = remapSelection(before, api.getDiagram(), selection);
        if (next.length) api.setSelection(next);
      }
    } finally {
      this.applying = false;
    }
    if (!opts.keepSelection) this.selectInEditor(this.store.selected());
  }

  protected onChange(_doc: DiagramFile): void {
    if (this.applying || !this.inEditor || !this.loaded()) return;
    this.dirty = true;
    this.problems.set([]);
    this.save.set('pending');
    this.schedule();
  }

  protected onSelection(ids: string[]): void {
    this.store.sldHasSelection.set(ids.length > 0 || this.hasOtherSelection());
    this.publishSelection(ids);
    if (ids.length && !this.applying && !this.syncingSelection) {
      this.store.fullDeviceSheet.set(false);
      this.store.openDrawer('properties');
    }
    if (this.applying || this.syncingSelection || !this.api) return;
    if (ids.length !== 1) return;
    const device = deviceOfRef(refOfId(this.api.getDiagram(), ids[0]));
    const current = this.store.selected();
    if (device && (current?.type !== device.type || current?.id !== device.id)) this.store.selected.set(device);
    else if (!device && current) this.store.selected.set(null);
  }

  /** The editor holds the diagram of the feeder on screen as the network is now. */
  private current(): boolean {
    const code = this.editing();
    if (!code || code !== this.inEditor || !this.loaded() || this.loadedVersion !== this.store.sldVersion()) return false;
    return this.views().get(code)?.revision === this.base;
  }

  /** Show what was named before its diagram was loaded. */
  private showOutline(): void {
    const later = this.outlineLater;
    if (!later || !this.current()) return;
    this.outlineLater = null;
    this.showRefs(findingRefs(later.ids), later.quiet);
  }

  /**
   * Select the drawn items with these refs and frame them (validation findings, voice). `quiet`: the drawer does not
   * open for them. While the diagram is being loaded they wait for it.
   */
  private showRefs(refs: string[], quiet = false): void {
    if (!refs.length) return;
    this.outlineLater = null;
    if (!this.current()) {
      this.outlineLater = { ids: refs, quiet };
      return;
    }
    const api = this.api;
    if (!api) return;
    const doc = api.getDiagram();
    const ids = new Set(idsOfRefs(doc, refs));
    if (!ids.size) {
      this.store.notify('Not drawn in this diagram (only in the network data)', 'info');
      return;
    }
    const wires = (doc.wires ?? []).filter((w) => ids.has(w.id));
    const items = [...ids].filter((id) => !wires.some((w) => w.id === id));
    const state = api.store.getState() as unknown as { setSelectedWire?: (id: string | null) => void };
    this.syncingSelection = quiet; // else onSelection opens the properties
    try {
      if (items.length) api.setSelection(items);
      else if (wires.length) state.setSelectedWire?.(wires[0].id);
    } finally {
      this.syncingSelection = false;
    }
    // frame them: placements, bus spans and wire paths
    const pts: [number, number][] = [];
    for (const id of items) {
      const at = doc.layout?.[id]?.at;
      if (at) pts.push(at);
      const bus = (doc.buses ?? []).find((b) => b.id === id)?.layout;
      if (bus) {
        const [x, y] = bus.at;
        const half = bus.span / 2;
        if ((bus.rot ?? 0) % 180) pts.push([x, y - half], [x, y + half]);
        else pts.push([x - half, y], [x + half, y]);
      }
      const j = (doc.junctions ?? []).find((x) => x.id === id)?.layout;
      if (j) pts.push(j.at);
    }
    for (const w of wires) for (const p of w.path ?? []) pts.push(p);
    if (!pts.length) return;
    const xs = pts.map((p) => p[0]);
    const ys = pts.map((p) => p[1]);
    const pad = 120;
    const x = Math.min(...xs) - pad;
    const y = Math.min(...ys) - pad;
    const w = Math.max(Math.max(...xs) - Math.min(...xs) + 2 * pad, 360);
    const h = Math.max(Math.max(...ys) - Math.min(...ys) + 2 * pad, 260);
    fitToWorldRect({ x, y, w, h });
  }

  /** The selected items as network refs, for the screen context (docs/voice-control.md §4; at most 50). */
  private publishSelection(ids: string[]): void {
    const doc = this.api?.getDiagram();
    const items = doc
      ? ids.slice(0, 50).flatMap((id) => {
          const p = parseRef(refOfId(doc, id));
          return p ? [{ type: p.type, id: p.id }] : [];
        })
      : [];
    const current = this.store.sldSelected();
    if (items.length || current.length) this.store.sldSelected.set(items);
  }

  /** Voice / agent zoom in the Schematic view: a step around the centre, or a percentage (100 = 1:1). */
  private zoomDiagram(step?: 1 | -1, level?: number): void {
    const vp = getViewportApi();
    const pane = this.editorHost()?.nativeElement;
    const host = pane?.querySelector<HTMLElement>('.ole-canvas-root') ?? pane; // the editor zooms around its canvas centre
    if (!vp || !host) return;
    const now = vp.getViewport();
    const target = level !== undefined ? level / 100 : step === 1 ? now.scale * DIAGRAM_ZOOM_STEP : now.scale / DIAGRAM_ZOOM_STEP;
    const next = Math.min(8, Math.max(0.02, target));
    const rect = host.getBoundingClientRect();
    const cx = rect.width / 2;
    const cy = rect.height / 2;
    const ratio = next / now.scale;
    vp.setViewport({ tx: cx - (cx - now.tx) * ratio, ty: cy - (cy - now.ty) * ratio, scale: next });
  }

  private clearEditorSelection(): void {
    this.store.sldSelected.set([]);
    if (!this.api || !this.api.getSelection().length) return;
    this.api.setSelection([]);
  }

  /** A wire, node, annotation or sheet selected (not reported by selectionChange). */
  private hasOtherSelection(): boolean {
    const s = this.api?.store.getState() as unknown as Record<string, unknown> | undefined;
    if (!s) return false;
    return !!s['selectedWire'] || !!s['selectedNode'] || !!s['selectedSheet'] || ((s['selectedAnnotations'] as unknown[]) ?? []).length > 0;
  }

  private selectInEditor(sel: { type: string; id: string } | null): void {
    const api = this.api;
    if (!api || !sel || !this.loaded()) return;
    const id = idOfRef(api.getDiagram(), refOfDevice(sel));
    if (!id) return;
    const current = api.getSelection();
    if (current.length === 1 && current[0] === id) return;
    this.syncingSelection = true;
    try {
      api.setSelection([id]);
    } finally {
      this.syncingSelection = false;
    }
  }

  // ------------------------------------------------------------------ loading
  private async load(codes: string[], version: number): Promise<void> {
    const request = ++this.loadRequest;
    if (version !== this.loadedVersion) {
      await this.flush();
      if (request !== this.loadRequest) return;
      this.loadedVersion = version;
      this.inflight.clear();
      this.views.set(new Map()); // the network changed: every ticked diagram is fetched again
    }
    const missing = codes.filter((c) => !this.views().has(c));
    if (!missing.length) return;
    this.loading.set(true);
    try {
      await Promise.all(missing.map((code) => this.fetch(code).then((view) => {
        if (!view || request !== this.loadRequest || this.destroyed) return;
        this.views.set(new Map(this.views()).set(code, view));
        if (code === this.inEditor) this.arrived(view);
        if (this.focusPending === code && code === this.inEditor) {
          this.focusPending = null;
          this.api?.fit();
        }
        this.showOutline(); // after the fit: what was named is framed
      })));
    } finally {
      if (request === this.loadRequest) this.loading.set(false);
    }
  }

  /** The editing feeder's document arrived: show it unless the user has unsaved edits in the editor. */
  private arrived(view: SldView): void {
    if (this.dirty) return; // never clobber edits; the save that follows is refused (older revision) and reloads
    const first = !this.loaded();
    this.base = view.revision;
    this.put(view.diagram, { fit: first, keepSelection: !first });
    this.loaded.set(true);
  }

  private fetch(code: string): Promise<SldView | null> {
    let pending = this.inflight.get(code);
    if (!pending) {
      pending = firstValueFrom(this.http.sld(code))
        .catch((err: { error?: { detail?: string } }) => {
          this.store.notify(err?.error?.detail ?? `Could not draw the diagram of ${code}`, 'error');
          return null;
        })
        .finally(() => this.inflight.delete(code));
      this.inflight.set(code, pending);
    }
    return pending;
  }

  // ------------------------------------------------------------------ saving
  private schedule(): void {
    if (this.saveTimer) clearTimeout(this.saveTimer);
    this.saveTimer = setTimeout(() => void this.flush(), SAVE_DELAY_MS);
  }

  /** Save the editor's document now if it has unsaved edits (also waits for a save in flight). */
  async flush(): Promise<void> {
    if (this.saveTimer) clearTimeout(this.saveTimer);
    this.saveTimer = null;
    while (this.saving) await this.saving;
    const code = this.inEditor;
    const api = this.api;
    if (!this.dirty || !code || !api) return;
    const sent = api.getDiagram();
    this.dirty = false;
    this.save.set('saving');
    this.saving = this.send(code, sent, this.base).finally(() => (this.saving = null));
    await this.saving;
    this.showOutline();
    if (this.dirty && !this.destroyed) this.schedule();
  }

  private async send(code: string, sent: DiagramFile, base: number): Promise<void> {
    try {
      const result = await firstValueFrom(this.http.saveSld(code, sent, base));
      const current = this.inEditor === code && this.api ? this.api.getDiagram() : sent;
      const outcome = outcomeOfSave(sent, current, result);
      this.views.set(new Map(this.views()).set(code, {
        feeder_code: code,
        revision: outcome.revision,
        diagram: outcome.replaceWith ?? sent,
      }));
      if (this.inEditor === code) this.base = outcome.revision;
      if (outcome.replaceWith && this.inEditor === code) this.put(outcome.replaceWith, { fit: false, keepSelection: true });
      if (outcome.stillDirty) this.dirty = true;
      this.save.set(this.dirty ? 'pending' : 'saved');
      if (outcome.networkChanged) {
        this.store.networkChanged(code);
        if (outcome.notice) this.store.notify(outcome.notice, 'success');
      }
    } catch (err) {
      const failure = failureOfSave(err);
      this.save.set('error');
      if (failure.kind === 'conflict') {
        this.store.notify(`The diagram of ${code} was changed elsewhere; reloaded`, 'error');
        const fresh = await firstValueFrom(this.http.sld(code)).catch(() => null);
        if (fresh) {
          this.views.set(new Map(this.views()).set(code, fresh));
          if (this.inEditor === code) {
            this.base = fresh.revision;
            this.put(fresh.diagram, { fit: false, keepSelection: true });
          }
          this.save.set('saved');
        }
      } else if (failure.kind === 'invalid') {
        this.problems.set(failure.messages); // the drawing stays as the user left it
        this.store.notify(failure.messages[0], 'error');
      } else {
        this.dirty = true; // try again with the next edit
        this.store.notify(failure.message, 'error');
      }
    }
  }

  // ------------------------------------------------------------------ actions
  protected async undo(): Promise<void> {
    const api = this.api;
    if (api && api.store.getState().past.length > 0) {
      api.undo(); // a drawing edit: undone locally, then saved like any edit
      return;
    }
    await this.flush();
    await this.store.undo(); // the last network change (commands, saves that changed the network)
  }

  protected async relayout(): Promise<void> {
    const code = this.inEditor;
    if (!code) return;
    await this.flush();
    try {
      const view = await firstValueFrom(this.http.sldLayout(code));
      this.views.set(new Map(this.views()).set(code, view));
      if (this.inEditor === code) {
        this.base = view.revision;
        this.put(view.diagram, { fit: true });
      }
      this.loaded.set(true);
      this.save.set('saved');
      this.store.notify(`Diagram of ${code} laid out automatically`, 'success');
    } catch (err) {
      this.store.notify((err as { error?: { detail?: string } })?.error?.detail ?? 'Layout failed', 'error');
    }
  }
}

/** A stand-in picture per feeder: 2 to 5 drops whose spacing and depth come from the code, so the previews differ. */
function thumbShape(code: string): { drops: number[]; depth: number } {
  let h = 0;
  for (const ch of code) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  const n = 2 + (h % 4);
  const step = 80 / (n - 1);
  return { drops: Array.from({ length: n }, (_, i) => Math.round(20 + i * step)), depth: 4 + ((h >> 3) % 6) };
}
