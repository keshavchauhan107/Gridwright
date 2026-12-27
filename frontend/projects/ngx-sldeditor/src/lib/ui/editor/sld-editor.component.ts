/**
 * `<sld-editor>` — the full editor. Angular port of the React original's
 * `<OneLineEditor>` + `EditorShell`.
 *
 * Same store, same tools, same rules, same floating layout: the canvas fills
 * the editor and the chrome floats over it (EditorShell):
 *
 *   top-left    sld-top-bar          (the demo's DemoTopBar: brand, File, Export)
 *   right       sld-right-panel      (properties / sheet inspector)
 *   bottom-left sld-left-panel       (outline tab + panel)
 *   bottom      sld-floating-toolbar (tool hint pill + tools, undo/redo, layout)
 *   bottom-right sld-view-toolbar    (zoom, fit, grid, labels, checks)
 *   popovers    sld-library-popover (Place tool), contextual toolbars, onboarding
 *
 * Every piece is switchable through `SldEditorConfig.features`. A host keeps
 * its own floating controls clear of the bars with the `--ole-*-inset`
 * variables (set on any ancestor), exactly like the original.
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  ViewEncapsulation,
  afterNextRender,
  computed,
  contentChild,
  effect,
  Injector,
  inject,
  input,
  output,
  untracked,
  viewChild,
} from '@angular/core';
import type { StoreApi } from 'zustand/vanilla';
import type { DiagramFile, ElementId, Underlay } from '../../core/model';
import { SldInspectorSection } from './inspector-section.directive';
import {
  configureEditorPersistence,
  rehydrateEditorStore,
  useEditorStore,
  type EditorState,
} from '../../core/store';
import { fitToContentSoon } from '../../core/canvas/fit-to-content';
import { nextFrames, viewPicture } from '../../core/canvas/view-picture';
import { installKeyboardShortcuts } from '../../core/canvas/keyboard-shortcuts';
import { useLocale, type Locale } from '../../core/i18n';
import {
  applyTheme,
  getInitialTheme,
  setThemeTarget,
  type Theme,
} from '../../core/hooks/use-theme';
import { useHostActions, type HealthEvent } from '../../core/hooks/use-host-actions';
import { buildExportSvg, downloadPng, downloadSvg, exportPng } from '../../core/lib/export-image';
import { buildExportDxf, downloadDxf } from '../../core/lib/export-dxf';
import { SLD_EDITOR_CONFIG, mergeConfig, type SldEditorConfigInput } from '../config';
import { SldEditorContext } from './editor-context';
import { SldContextMenu, SldContextMenuHostComponent } from '../shared/context-menu';
import { SldCanvasComponent } from '../canvas/canvas.component';
import { SldElementHoverLabel } from '../canvas/element-hover-label';
import { SldTopBar } from '../chrome/top-bar';
import { SldFloatingToolbar } from '../chrome/floating-toolbar';
import { SldViewToolbar } from '../chrome/view-toolbar';
import { SldContextualToolbar } from '../chrome/contextual-toolbar';
import { SldAnnotationEditToolbar } from '../chrome/annotation-edit-toolbar';
import { SldOnboardingCard } from '../chrome/onboarding-card';
import { SldLeftPanel } from '../panels/left-panel';
import { SldRightPanel } from '../panels/right-panel';
import { SldLibraryPopover } from '../panels/library-popover';
import { fromStore } from '../store/store-signal';

/** The export options the original's ExportMenu passes (title, labels, annotations). */
export function exportOptions() {
  const { diagram } = useEditorStore.getState();
  return {
    title: diagram.meta?.title,
    labelMode: diagram.meta?.labelMode,
    labelFontSize: diagram.meta?.labelFontSize,
    annotations: diagram.annotations,
  };
}

/** Download base name: the opened file's name, else the title, else `diagram`. */
export function baseName(): string {
  const { diagram, fileSession } = useEditorStore.getState();
  return fileSession?.name?.replace(/\.json$/i, '') ?? diagram.meta?.title ?? 'diagram';
}

/** Imperative handle emitted by `(ready)` — for host apps and AI agents. */
export interface SldEditorApi {
  /** The underlying zustand store (same API as the React `useEditorStore`). */
  readonly store: StoreApi<EditorState>;
  getDiagram(): DiagramFile;
  /** Replace the document (one undo entry is NOT created — like the original). */
  setDiagram(diagram: DiagramFile, opts?: { fit?: boolean }): void;
  getSelection(): ElementId[];
  setSelection(ids: ElementId[]): void;
  undo(): void;
  redo(): void;
  fit(): void;
  exportSvg(): string;
  exportDxf(): string;
  downloadSvg(filename?: string): void;
  downloadPng(filename?: string, scale?: number): void;
  /** The diagram as a PNG that carries its `DiagramFile` (read back exactly by the platform). */
  exportPng(scale?: number): Promise<Blob>;
  /** What the canvas shows now, without toolbars and with what is selected in a blue box; `px`: its longer side. */
  picture(px?: number): Promise<HTMLCanvasElement | null>;
  downloadDxf(filename?: string): void;
}

@Component({
  selector: 'sld-editor',
  imports: [
    SldCanvasComponent,
    SldElementHoverLabel,
    SldTopBar,
    SldFloatingToolbar,
    SldViewToolbar,
    SldContextualToolbar,
    SldAnnotationEditToolbar,
    SldOnboardingCard,
    SldLeftPanel,
    SldRightPanel,
    SldLibraryPopover,
    SldContextMenuHostComponent,
  ],
  providers: [SldEditorContext, SldContextMenu],
  changeDetection: ChangeDetectionStrategy.OnPush,
  encapsulation: ViewEncapsulation.None,
  host: { class: 'sld-editor-host' },
  template: `
    <div
      #root
      class="ole-root"
      [class.ole-readonly]="readOnly()"
      [attr.data-theme]="ctx.theme()"
      [attr.dir]="dir()"
    >
      <!-- EditorShell -->
      <div #shell class="relative h-full w-full overflow-hidden bg-background text-foreground">
        <sld-canvas />
        @if (readOnly()) {
          <!-- View-only: canvas + zoom/fit controls + hover labels, no editing
               chrome (panels, tools, contextual/library popovers, onboarding). -->
          @if (f().viewControls) {
            <sld-view-toolbar />
          }
          @if (f().hoverLabel) {
            <sld-element-hover-label />
          }
        } @else {
          @if (f().outline) {
            <sld-left-panel />
          }
          @if (f().inspector && f().floatingPanels) {
            <sld-right-panel />
          }
          @if (f().toolRail || f().statusBar) {
            <sld-floating-toolbar><ng-content select="[sldToolbarEnd]" /></sld-floating-toolbar>
          }
          @if (f().viewControls) {
            <sld-view-toolbar />
          }
          @if (f().contextualToolbar) {
            <sld-contextual-toolbar />
            <sld-annotation-edit-toolbar />
          }
          @if (f().library && f().floatingPanels) {
            <sld-library-popover />
          }
          @if (f().onboarding) {
            <sld-onboarding-card />
          }
          @if (f().hoverLabel) {
            <sld-element-hover-label />
          }
        }
        @if (f().header) {
          <!-- The original demo's DemoTopBar (top-left glass bar). -->
          <sld-top-bar><ng-content select="[sldTopBar]" /></sld-top-bar>
        }
        <sld-context-menu-host />
      </div>
    </div>
  `,
})
export class SldEditorComponent {
  /** The editor's injector: hosts render its panels elsewhere with it (`floatingPanels: false`), e.g.
   *  `*ngComponentOutlet="SldRightPanel; injector: editor.injector; inputs: { docked: true }"`. */
  readonly injector = inject(Injector);
  /** Initial document. Seeded only if the store is empty (like the original), unless `readOnly`. */
  readonly diagram = input<DiagramFile | undefined>(undefined);
  /** View-only mode: pan/zoom only, no editing chrome, nothing persisted. */
  readonly readOnly = input<boolean>(false);
  /** Force the UI language (overrides config). */
  readonly locale = input<Locale | undefined>(undefined);
  /** Force the colour mode (overrides config). */
  readonly theme = input<Theme | undefined>(undefined);
  /** Per-instance configuration, merged over `provideSldEditor(...)`. */
  readonly config = input<SldEditorConfigInput | undefined>(undefined);
  /** Image drawn in world coordinates below the diagram. */
  readonly underlay = input<Underlay | null | undefined>(undefined);
  /** Host section of the element inspector (`<ng-template sldInspectorSection>`). */
  private readonly inspectorSection = contentChild(SldInspectorSection);

  /**
   * Host's "create a component" flow (e.g. an AI agent). When set, the
   * palette offers a "Create component" button. Omit to hide it.
   */
  readonly onCreateComponent = input<(() => void) | null>(null);
  /** Export one drawing sheet. When set, the sheet inspector offers "Export this sheet". */
  readonly onExportSheet = input<((sheetId: string) => void) | null>(null);
  /** Health-check interactions (open / dismiss / restore / fix), for analytics. */
  readonly healthEvent = output<HealthEvent>();
  /** Every document change (edits, undo/redo, load). */
  readonly diagramChange = output<DiagramFile>();
  /** Selected element ids changed. */
  readonly selectionChange = output<ElementId[]>();
  /** Emitted once after the first render with the imperative API. */
  readonly ready = output<SldEditorApi>();

  protected readonly ctx = inject(SldEditorContext);
  private readonly appConfig = inject(SLD_EDITOR_CONFIG);
  private readonly rootRef = viewChild.required<ElementRef<HTMLDivElement>>('root');
  private readonly shellRef = viewChild.required<ElementRef<HTMLDivElement>>('shell');
  private readonly canvas = viewChild(SldCanvasComponent);

  protected readonly f = this.ctx.features;
  private readonly locale$ = fromStore(useLocale, (s) => s.locale);
  protected readonly dir = computed(() =>
    ['ar', 'he', 'fa'].includes(this.locale$()) ? 'rtl' : 'ltr',
  );

  /** The imperative API (also emitted through `ready`). */
  readonly api: SldEditorApi = {
    store: useEditorStore,
    getDiagram: () => useEditorStore.getState().diagram,
    setDiagram: (d, opts) => {
      useEditorStore.getState().setDiagram(d);
      if (opts?.fit !== false) fitToContentSoon();
    },
    getSelection: () => useEditorStore.getState().selection,
    setSelection: (ids) => useEditorStore.getState().setSelection(ids),
    undo: () => useEditorStore.getState().undo(),
    redo: () => useEditorStore.getState().redo(),
    fit: () => fitToContentSoon(),
    exportSvg: () => buildExportSvg(useEditorStore.getState().internal, exportOptions()),
    exportDxf: () => buildExportDxf(useEditorStore.getState().internal, exportOptions()),
    downloadSvg: (name) =>
      downloadSvg(useEditorStore.getState().internal, name ?? `${baseName()}.svg`, exportOptions()),
    downloadPng: (name, scale) =>
      downloadPng(useEditorStore.getState().internal, name ?? `${baseName()}.png`, {
        ...exportOptions(),
        scale: scale ?? 2,
        diagram: useEditorStore.getState().diagram,
      }),
    exportPng: (scale) =>
      exportPng(useEditorStore.getState().internal, {
        ...exportOptions(),
        scale: scale ?? 2,
        diagram: useEditorStore.getState().diagram,
      }),
    picture: async (px) => {
      await nextFrames();
      return viewPicture(useEditorStore.getState().internal, exportOptions(), px ?? 1280);
    },
    downloadDxf: (name) =>
      downloadDxf(useEditorStore.getState().internal, name ?? `${baseName()}.dxf`, exportOptions()),
  };

  constructor() {
    const destroyRef = inject(DestroyRef);

    // 1. Resolve configuration (app providers → [config] input).
    effect(() => {
      const cfg = mergeConfig(this.appConfig, this.config());
      untracked(() => this.ctx.config.set(cfg));
    });

    // 1b. Host inspector section + underlay.
    effect(() => {
      const tpl = this.inspectorSection()?.template ?? null;
      const underlay = this.underlay() ?? null;
      untracked(() => {
        this.ctx.inspectorSection.set(tpl);
        this.ctx.underlay.set(underlay);
      });
    });

    // 2. Host callbacks. Only advertise the ones the host subscribed to, so
    //    the palette / sheet inspector hide buttons nobody handles.
    effect(() => {
      const ro = this.readOnly();
      const create = this.onCreateComponent();
      const exportSheet = this.onExportSheet();
      untracked(() => {
        useHostActions.getState().setHostActions({
          onCreateComponent: ro || !create ? null : create,
          onHealthEvent: ro ? null : (e) => this.healthEvent.emit(e),
          onExportSheet: ro || !exportSheet ? null : exportSheet,
        });
      });
    });

    // 3. Read-only flag first, then seed the diagram (same order as the original).
    effect(() => {
      const ro = this.readOnly();
      untracked(() => useEditorStore.getState().setReadOnly(ro));
    });
    effect(() => {
      const d = this.diagram();
      const ro = this.readOnly();
      untracked(() => {
        if (!d) return;
        if (ro) {
          useEditorStore.getState().setDiagram(d);
          useEditorStore.getState().setActiveTool('pan');
          fitToContentSoon();
          return;
        }
        // Editor: don't clobber persisted / in-progress work. Hosts wanting
        // to force-replace call `api.setDiagram`.
        if (useEditorStore.getState().diagram.elements.length === 0) {
          useEditorStore.getState().setDiagram(d);
          fitToContentSoon();
        }
      });
    });

    // 4. Locale + theme.
    effect(() => {
      const loc = this.locale() ?? this.ctx.config().locale;
      if (loc) untracked(() => useLocale.getState().setLocale(loc));
    });
    effect(() => {
      const cfg = this.ctx.config();
      const forced = this.theme() ?? cfg.theme;
      untracked(() => {
        setThemeTarget(cfg.themeTarget);
        const next = forced ?? this.ctx.theme();
        this.ctx.theme.set(next);
      });
    });
    effect(() => {
      const theme = this.ctx.theme();
      const root = this.ctx.root();
      untracked(() => applyTheme(theme, root));
    });

    // 5. Design-token overrides.
    effect(() => {
      const tokens = this.ctx.config().tokens;
      const root = this.ctx.root();
      if (!root) return;
      for (const [k, v] of Object.entries(tokens)) root.style.setProperty(k, v);
    });

    // 6. Keep the active tool inside the configured tool set.
    const unsubTool = useEditorStore.subscribe((s) => {
      if (s.readOnly) return;
      if (!this.ctx.toolEnabled(s.activeTool)) s.setActiveTool('select');
    });

    // 7. Host notifications.
    const unsubChanges = useEditorStore.subscribe((s, prev) => {
      if (s.diagram !== prev.diagram) this.diagramChange.emit(s.diagram);
      if (s.selection !== prev.selection) this.selectionChange.emit(s.selection);
    });

    this.ctx.theme.set(getInitialTheme());

    afterNextRender(() => {
      const root = this.rootRef().nativeElement;
      this.ctx.root.set(root);
      // The original's useObservedWidth(rootRef): drives the tier and the
      // bottom-row fit.
      const shell = this.shellRef().nativeElement;
      // A 0 width is a hidden editor (display:none tab, not laid out yet):
      // treat it as unmeasured rather than collapsing to the phone layout.
      const px = (name: string) => parseFloat(getComputedStyle(shell).getPropertyValue(name)) || 0;
      const applyWidth = () => {
        this.ctx.insets.set({ left: px('--ole-left-inset'), right: px('--ole-right-inset') });
        this.ctx.width.set(shell.clientWidth || null);
      };
      applyWidth();
      const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(applyWidth);
      ro?.observe(shell);
      const cfg = this.ctx.config();
      configureEditorPersistence(cfg.persistence);
      void rehydrateEditorStore().then(() => {
        // A persisted document wins over `diagram` (the original's rule);
        // seed only if storage was empty.
        const d = this.diagram();
        if (d && !this.readOnly() && useEditorStore.getState().diagram.elements.length === 0) {
          useEditorStore.getState().setDiagram(d);
        }
        fitToContentSoon();
      });
      const uninstallShortcuts = cfg.features.keyboardShortcuts && !this.readOnly()
        ? installKeyboardShortcuts()
        : () => {};
      const uninstallFocus = installFocusGuards();
      this.ready.emit(this.api);
      destroyRef.onDestroy(() => {
        ro?.disconnect();
        uninstallShortcuts();
        uninstallFocus();
      });
    });

    destroyRef.onDestroy(() => {
      unsubTool();
      unsubChanges();
      useHostActions.getState().setHostActions({
        onCreateComponent: null,
        onHealthEvent: null,
        onExportSheet: null,
      });
    });
  }

  /** The editor canvas component (viewport host), once rendered. */
  get canvasComponent(): SldCanvasComponent | undefined {
    return this.canvas();
  }
}

/**
 * Keep keyboard focus where shortcuts can reach it (port of the original's
 * `useFocusGuards`): chrome buttons never steal focus on mouse press, and a
 * press on the canvas blurs the focused field — which is what commits an
 * in-progress name/text edit before a tool acts on the click.
 */
function installFocusGuards(): () => void {
  const onMouseDown = (e: MouseEvent) => {
    const t = e.target as HTMLElement | null;
    if (!t) return;
    // Don't steal text selection or input focus.
    if (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable) return;
    const btn = t.closest('button');
    if (btn && btn.closest('.ole-glass')) e.preventDefault();
  };
  const onCanvasPointerDown = (e: Event) => {
    const t = e.target as HTMLElement | null;
    if (!t || !t.closest('.ole-canvas-root')) return;
    const active = document.activeElement as HTMLElement | null;
    if (!active || active === document.body) return;
    if (active.contains(t)) return;
    active.blur();
  };
  window.addEventListener('mousedown', onMouseDown);
  window.addEventListener('pointerdown', onCanvasPointerDown, true);
  return () => {
    window.removeEventListener('mousedown', onMouseDown);
    window.removeEventListener('pointerdown', onCanvasPointerDown, true);
  };
}
