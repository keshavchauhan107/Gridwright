/**
 * Port of the React original's `canvas/CanvasSvg.tsx` — the editor canvas.
 *
 * Owns the pan/zoom viewport `<g>`, the dot-grid background and the
 * active-tool dispatcher. Layers are children of the viewport so they
 * pan/zoom together.
 *
 * Z-order (back to front): grid → drawing sheets → buses → wires →
 * elements → selection → terminals → wire preview → place ghost. Sheets are
 * the bottom-most drawn layer: a frame sits under the drawing, never over it.
 *
 * The gesture code (viewport, tools, hover highlight) is the original's,
 * installed imperatively on the host element — no change detection runs
 * during a drag or wheel zoom.
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  afterNextRender,
  inject,
  viewChild,
} from '@angular/core';
import {
  BoxSelect,
  Clipboard,
  Copy,
  FlipHorizontal,
  Redo2,
  RotateCw,
  Scissors,
  Trash2,
  Undo2,
} from 'lucide';
import { createViewport, type ViewportHandle } from '../../core/canvas/viewport';
import { attachTools } from '../../core/canvas/tools-attach';
import { installHoverHighlight } from '../../core/canvas/hover-highlight';
import { setViewportApi } from '../../core/canvas/viewport-bus';
import { dropElement } from '../../core/canvas/drop-on-bus';
import { hitSheet } from '../../core/canvas/sheet-hit';
import {
  hitAnnotation,
  hitElement,
  hitElementLabel,
  hitNode,
} from '../../core/canvas/hit-test';
import { dispatchSyntheticPointerCancel } from '../../core/canvas/synthetic-pointer-cancel';
import { exitDrawingState } from '../../core/canvas/keyboard-shortcuts';
import { SldI18n } from '../i18n/i18n.service';
import { injectEditorStore } from '../store/store-signal';
import { SldContextMenu, type ContextMenuEntry } from '../shared/context-menu';
import { SldEditorContext } from '../editor/editor-context';
import { SldSheetLayer } from './layers/sheet-layer';
import { SldUnderlayLayer } from './layers/underlay-layer';
import { SldBusLayer } from './layers/bus-layer';
import { SldWireLayer } from './layers/wire-layer';
import { SldJunctionLayer } from './layers/junction-layer';
import { SldSolderDotLayer } from './layers/solder-dot-layer';
import { SldElementLayer } from './layers/element-layer';
import { SldAnnotationLayer } from './layers/annotation-layer';
import { SldPinLabelLayer } from './layers/pin-label-layer';
import { SldBusNameLayer } from './layers/bus-name-layer';
import { SldFreeAnnotationLayer } from './layers/free-annotation-layer';
import { SldSelectionOverlay } from './layers/selection-overlay';
import { SldBusHandles } from './layers/bus-handles';
import { SldWireHandles } from './layers/wire-handles';
import { SldAnnotationHandles } from './layers/annotation-handles';
import { SldElementScaleHandles } from './layers/element-scale-handles';
import { SldHealthLayer } from './layers/health-layer';
import { SldTerminalLayer } from './layers/terminal-layer';
import { SldWirePreview } from './layers/wire-preview';
import { SldBusbarPreview } from './layers/busbar-preview';
import { SldAnnotationDraftPreview } from './layers/annotation-draft-preview';
import { SldPlaceGhost } from './layers/place-ghost';
import { SldMarqueeOverlay } from './layers/marquee-overlay';

const IS_MAC = typeof navigator !== 'undefined' && /Mac|iP(ad|hone|od)/.test(navigator.platform);
const MOD = IS_MAC ? '⌘' : 'Ctrl+';
const SHIFT = IS_MAC ? '⇧' : 'Shift+';

/**
 * Pick a world-space grid step (in snap units) so the rendered tile is at
 * least ~18 screen px. Steps are multiples of the snap step (10) along a
 * 1-2-5 series so every dot still lands on a snappable position.
 */
const GRID_STEPS = [10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000];
const MIN_SCREEN_STEP = 18;
function pickGridStep(scale: number): number {
  for (const w of GRID_STEPS) {
    if (w * scale >= MIN_SCREEN_STEP) return w;
  }
  return GRID_STEPS[GRID_STEPS.length - 1];
}

const LONG_PRESS_MS = 700;
const LONG_PRESS_MOVE_PX = 4;

@Component({
  selector: 'sld-canvas',
  imports: [
    SldUnderlayLayer,
    SldSheetLayer,
    SldBusLayer,
    SldWireLayer,
    SldJunctionLayer,
    SldSolderDotLayer,
    SldElementLayer,
    SldAnnotationLayer,
    SldPinLabelLayer,
    SldBusNameLayer,
    SldFreeAnnotationLayer,
    SldSelectionOverlay,
    SldBusHandles,
    SldWireHandles,
    SldAnnotationHandles,
    SldElementScaleHandles,
    SldHealthLayer,
    SldTerminalLayer,
    SldWirePreview,
    SldBusbarPreview,
    SldAnnotationDraftPreview,
    SldPlaceGhost,
    SldMarqueeOverlay,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'sld-canvas' },
  template: `
    <div
      #host
      class="ole-canvas-root absolute inset-0 overflow-hidden"
      (dragover)="onDragOver($event)"
      (drop)="onDrop($event)"
      (contextmenu)="onContextMenu($event)"
    >
      <svg class="ole-canvas-svg block h-full w-full" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <pattern #gridPattern id="ole-grid-dots" width="20" height="20" patternUnits="userSpaceOnUse">
            <!-- Dot at the cell corner so every visible dot lands on a snap position. -->
            <circle cx="0" cy="0" r="2" fill="var(--canvas-grid-strong)" />
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill="url(#ole-grid-dots)" />
        <g #group class="ole-viewport">
          <g sld-underlay-layer [underlay]="ctx.underlay()"></g>
          <g sld-sheet-layer></g>
          <g sld-bus-layer></g>
          <g sld-wire-layer></g>
          <g sld-junction-layer></g>
          <g sld-solder-dot-layer></g>
          <g sld-element-layer></g>
          <g sld-annotation-layer></g>
          <g sld-pin-label-layer></g>
          <g sld-bus-name-layer></g>
          <g sld-free-annotation-layer></g>
          <g sld-selection-overlay></g>
          <g sld-bus-handles></g>
          <g sld-wire-handles></g>
          <g sld-annotation-handles></g>
          <g sld-element-scale-handles></g>
          @if (ctx.feature('health')) {
            <g sld-health-layer></g>
          }
          <g sld-terminal-layer></g>
          <g sld-wire-preview></g>
          <g sld-busbar-preview></g>
          <g sld-annotation-draft-preview></g>
          <g sld-place-ghost></g>
          <g sld-marquee-overlay></g>
        </g>
      </svg>
    </div>
  `,
})
export class SldCanvasComponent {
  private readonly hostRef = viewChild.required<ElementRef<HTMLDivElement>>('host');
  private readonly groupRef = viewChild.required<ElementRef<SVGGElement>>('group');
  private readonly gridRef = viewChild.required<ElementRef<SVGPatternElement>>('gridPattern');

  protected readonly ctx = inject(SldEditorContext);
  private readonly store = injectEditorStore();
  private readonly menu = inject(SldContextMenu);
  private readonly i18n = inject(SldI18n);
  private viewport: ViewportHandle | null = null;

  constructor() {
    const destroyRef = inject(DestroyRef);
    afterNextRender(() => {
      const host = this.hostRef().nativeElement;
      const group = this.groupRef().nativeElement;
      const viewport = createViewport(host, group);
      this.viewport = viewport;
      setViewportApi(viewport);
      const detachTools = attachTools(host, viewport, this.store);
      const detachHover = installHoverHighlight(host, this.store);
      const unsubGrid = this.installGridSync(viewport);
      const detachLongPress = this.installLongPress(host);
      destroyRef.onDestroy(() => {
        detachLongPress();
        unsubGrid();
        detachHover();
        detachTools();
        viewport.destroy();
        setViewportApi(null);
        this.viewport = null;
      });
    });
  }

  /** The canvas host element (`.ole-canvas-root`). */
  get hostElement(): HTMLDivElement {
    return this.hostRef().nativeElement;
  }

  // Dot grid: locked to world coordinates (so dots line up with snap
  // targets) while the visible spacing adapts to zoom.
  private installGridSync(viewport: ViewportHandle): () => void {
    const sync = (vp: { tx: number; ty: number; scale: number }) => {
      const el = this.gridRef().nativeElement;
      const worldStep = pickGridStep(vp.scale);
      const screenStep = worldStep * vp.scale;
      el.setAttribute('width', String(screenStep));
      el.setAttribute('height', String(screenStep));
      el.setAttribute('patternTransform', `translate(${vp.tx} ${vp.ty})`);
    };
    sync(viewport.getViewport());
    return viewport.subscribe(sync);
  }

  // Long-press → context menu (touch-only equivalent of right-click). Native
  // listeners so they fire deterministically alongside the tool handlers.
  private installLongPress(host: HTMLElement): () => void {
    let timer: number | undefined;
    let data: { pointerId: number; x: number; y: number; target: EventTarget | null } | null = null;
    const cancel = () => {
      if (timer !== undefined) window.clearTimeout(timer);
      timer = undefined;
      data = null;
    };
    const onDown = (e: PointerEvent) => {
      if (e.pointerType !== 'touch') return;
      cancel();
      data = { pointerId: e.pointerId, x: e.clientX, y: e.clientY, target: e.target };
      timer = window.setTimeout(() => {
        const d = data;
        data = null;
        timer = undefined;
        if (!d) return;
        dispatchSyntheticPointerCancel(host, d.pointerId);
        this.openContextMenuAt(d.x, d.y, d.target);
      }, LONG_PRESS_MS);
    };
    const onMove = (e: PointerEvent) => {
      if (!data || e.pointerId !== data.pointerId) return;
      if (Math.hypot(e.clientX - data.x, e.clientY - data.y) > LONG_PRESS_MOVE_PX) cancel();
    };
    const onEnd = (e: PointerEvent) => {
      if (!data || e.pointerId !== data.pointerId) return;
      cancel();
    };
    host.addEventListener('pointerdown', onDown);
    host.addEventListener('pointermove', onMove);
    host.addEventListener('pointerup', onEnd);
    host.addEventListener('pointercancel', onEnd);
    return () => {
      cancel();
      host.removeEventListener('pointerdown', onDown);
      host.removeEventListener('pointermove', onMove);
      host.removeEventListener('pointerup', onEnd);
      host.removeEventListener('pointercancel', onEnd);
    };
  }

  protected onDragOver(e: DragEvent): void {
    if (e.dataTransfer?.types.includes('application/x-oneline-kind')) {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    }
  }

  protected onDrop(e: DragEvent): void {
    if (this.store.getState().readOnly || !this.viewport) return;
    const kind = e.dataTransfer?.getData('application/x-oneline-kind');
    if (!kind) return;
    e.preventDefault();
    const pt = this.viewport.screenToSvg(e.clientX, e.clientY);
    dropElement(kind, pt);
  }

  protected onContextMenu(e: MouseEvent): void {
    e.preventDefault();
    this.openContextMenuAt(e.clientX, e.clientY, e.target);
  }

  /**
   * Open the context menu at a screen point, hit-testing the target so the
   * selection-aware items reflect what the user is pointing at. Shared by
   * right-click and touch long-press.
   */
  openContextMenuAt(clientX: number, clientY: number, target: EventTarget | null): void {
    if (!this.ctx.feature('contextMenu')) return;
    const t = (k: string) => this.i18n.t(k);
    const store = this.store.getState();
    if (store.readOnly) return;
    const tool = store.activeTool;
    if (tool === 'wire' || tool === 'busbar' || tool === 'junction' || tool === 'place') {
      exitDrawingState();
      return;
    }
    const annotationId = hitAnnotation(target);
    // A right-click on the label is a right-click on its device.
    const elementId = annotationId ? null : (hitElementLabel(target) ?? hitElement(target));
    if (annotationId) {
      if (!store.selectedAnnotations.includes(annotationId)) {
        store.setSelectedAnnotation(annotationId);
      }
    } else if (elementId) {
      if (!store.selection.includes(elementId)) store.setSelection([elementId]);
    } else {
      const nodeId = hitNode(target);
      if (nodeId && store.selectedNode !== nodeId) {
        store.setSelectedNode(nodeId);
      } else if (!nodeId) {
        // Right-click on a sheet's border / title block selects the sheet.
        const sheetId = hitSheet(target);
        if (sheetId && store.selectedSheet !== sheetId) store.setSelectedSheet(sheetId);
      }
    }

    const s = this.store.getState();
    const hasElementSelection = s.selection.length > 0;
    const hasAnnotationSelection = s.selectedAnnotations.length > 0;
    const hasSelection = hasElementSelection || hasAnnotationSelection;
    const hasNodeSelection = s.selectedNode != null;
    const sheetSelected = s.selectedSheet;
    const hasClipboard = !!s.clipboard;
    const hasAnyElement = s.diagram.elements.length > 0;
    const selectionIds = new Set(s.selection);
    const hasMovedLabel = s.diagram.elements.some(
      (el) => selectionIds.has(el.id) && el.labelOffset !== undefined,
    );
    const st = () => this.store.getState();
    const items: ContextMenuEntry[] = [
      { label: t('menu.undo'), shortcut: `${MOD}Z`, icon: Undo2, onSelect: () => st().undo(), disabled: s.past.length === 0 },
      { label: t('menu.redo'), shortcut: `${MOD}${SHIFT}Z`, icon: Redo2, onSelect: () => st().redo(), disabled: s.future.length === 0 },
      { type: 'separator' },
      { label: t('menu.cut'), shortcut: `${MOD}X`, icon: Scissors, onSelect: () => st().cutSelection(), disabled: !hasSelection },
      { label: t('menu.copy'), shortcut: `${MOD}C`, icon: Copy, onSelect: () => st().copySelection(), disabled: !hasSelection },
      { label: t('menu.paste'), shortcut: `${MOD}V`, icon: Clipboard, onSelect: () => st().pasteClipboard(), disabled: !hasClipboard },
      { type: 'separator' },
      { label: t('menu.rotate'), shortcut: 'R', icon: RotateCw, onSelect: () => st().rotateSelection(90), disabled: !hasElementSelection },
      { label: t('menu.mirror'), shortcut: 'M', icon: FlipHorizontal, onSelect: () => st().mirrorSelection(), disabled: !hasElementSelection },
      { label: t('menu.resetLabel'), icon: Undo2, onSelect: () => st().resetSelectionLabelOffset(), disabled: !hasMovedLabel },
      { type: 'separator' },
      {
        label: t('menu.selectAll'),
        shortcut: `${MOD}A`,
        icon: BoxSelect,
        onSelect: () => st().setSelection(st().diagram.elements.map((x) => x.id)),
        disabled: !hasAnyElement,
      },
      { type: 'separator' },
      {
        label: hasNodeSelection && !hasSelection ? t('menu.disconnect') : t('menu.delete'),
        shortcut: 'Del',
        icon: Trash2,
        destructive: true,
        onSelect: () => {
          // One call covers the mixed set in one undo entry. A selected sheet
          // is its own channel; removing it keeps its contents.
          if (sheetSelected) st().removeSheet(sheetSelected);
          else if (hasNodeSelection && !hasSelection) st().deleteSelectedNode();
          else st().deleteSelection();
        },
        disabled: !hasSelection && !hasNodeSelection && !sheetSelected,
      },
    ];
    this.menu.open(clientX, clientY, items);
  }
}
