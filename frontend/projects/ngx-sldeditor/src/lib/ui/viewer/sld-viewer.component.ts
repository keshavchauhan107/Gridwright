/**
 * `<sld-viewer>` — read-only runtime viewer. Port of the React original's
 * `OneLineViewer.tsx`.
 *
 * The editor's canvas without the editing: the same layer components draw a
 * `DiagramFile`, but
 *
 *   1. over a PRIVATE store (`createEditorStore()`, provided through
 *      `SLD_EDITOR_STORE`), so a viewer never reads or writes the editor's
 *      persisted document and several viewers can share a page with an editor;
 *   2. with a `SLD_RUNTIME` snapshot of resolved bindings that the layers read
 *      to add `data-alarm` / `data-quality`, hide symbols or swap labels, and
 *      `RuntimeOverlayLayer` draws the value / badge / `?` adornments.
 *
 * Pan (drag / middle button / space) and zoom (wheel / pinch) come from the
 * same viewport code the editor uses; tools, shortcuts, chrome, context menu
 * and the grid are absent.
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  Injectable,
  ViewEncapsulation,
  afterNextRender,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
  viewChild,
  type OnInit,
} from '@angular/core';
import type { StoreApi } from 'zustand/vanilla';
import { createEditorStore, type EditorState } from '../../core/store';
import type { DiagramFile, Underlay } from '../../core/model';
import { SldUnderlayLayer } from '../canvas/layers/underlay-layer';
import type { Theme } from '../../core/hooks/use-theme';
import type { TagSource } from '../../core/runtime/tag-source';
import { resolveBindings } from '../../core/runtime/bindings';
import { EMPTY_RUNTIME, type RuntimeSnapshot } from '../../core/runtime/runtime-context';
import { createViewport, type ViewportHandle } from '../../core/canvas/viewport';
import { fitToContentWith } from '../../core/canvas/fit-to-content';
import { hitElement, hitElementLabel } from '../../core/canvas/hit-test';
import { SLD_EDITOR_STORE, SLD_RUNTIME } from '../store/store-signal';
import { SldSheetLayer } from '../canvas/layers/sheet-layer';
import { SldBusLayer } from '../canvas/layers/bus-layer';
import { SldWireLayer } from '../canvas/layers/wire-layer';
import { SldJunctionLayer } from '../canvas/layers/junction-layer';
import { SldSolderDotLayer } from '../canvas/layers/solder-dot-layer';
import { SldElementLayer } from '../canvas/layers/element-layer';
import { SldAnnotationLayer } from '../canvas/layers/annotation-layer';
import { SldPinLabelLayer } from '../canvas/layers/pin-label-layer';
import { SldBusNameLayer } from '../canvas/layers/bus-name-layer';
import { SldFreeAnnotationLayer } from '../canvas/layers/free-annotation-layer';
import { SldSelectionOverlay } from '../canvas/layers/selection-overlay';
import { SldRuntimeOverlayLayer } from '../canvas/layers/runtime-overlay-layer';

/** Imperative handle emitted by `(ready)`. */
export interface SldViewerApi {
  /** Fit the whole diagram into the viewport (same as the initial fit). */
  fit(): void;
  /** Centre the viewport on an element / bus / junction and zoom in on it. */
  focus(id: string): void;
  /** Replace the selection. Ignored while `selectedIds` is controlled. */
  select(ids: string[]): void;
}

/** Payload of `(elementClick)`. */
export interface SldElementClick {
  id: string;
  event: MouseEvent;
}

/** Tag changes are batched and applied at most this often. */
const UPDATE_THROTTLE_MS = 100;
/** Frames to retry the initial fit while the canvas DOM is still attaching. */
const FIT_RETRY_FRAMES = 8;
/** Pointer travel below this is a click, above it a pan. */
const CLICK_THRESHOLD_PX = 4;
/** `focus(id)` zooms in to at least this scale. */
const FOCUS_MIN_SCALE = 1.5;
const HOVER_CLASS = 'ole-hover-element-host';

/** Per-viewer private state shared with the layers through DI. */
@Injectable()
class ViewerState {
  readonly store: StoreApi<EditorState> = (() => {
    const s = createEditorStore();
    s.getState().setReadOnly(true);
    s.getState().setActiveTool('pan');
    return s;
  })();
  readonly runtime = signal<RuntimeSnapshot>(EMPTY_RUNTIME);
}

/** Unit of each element's `value` binding, from the diagram's tag index. */
function unitsFor(diagram: DiagramFile): Record<string, string> {
  const units: Record<string, string> = {};
  const bindings = diagram.bindings;
  const tags = diagram.tags;
  if (!bindings || !tags) return units;
  const unitByPath = new Map<string, string>();
  for (const t of tags) if (t.unit) unitByPath.set(t.path, t.unit);
  for (const b of bindings) {
    if (b.prop !== 'value') continue;
    const u = unitByPath.get(b.tag);
    if (u) units[b.target] = u;
  }
  return units;
}

/** World coordinate of an element / bus / junction, for `focus()`. */
function worldPositionOf(s: EditorState, id: string): [number, number] | null {
  const place = s.internal.layout.get(id);
  if (place) return place.at;
  const bus = s.internal.buses.get(id);
  if (bus) return bus.geometry.at;
  const j = s.internal.junctions.get(id);
  if (j) return j.world;
  return null;
}

function cssEscape(s: string): string {
  return s.replace(/(["\\])/g, '\\$1');
}

@Component({
  selector: 'sld-viewer',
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
    SldRuntimeOverlayLayer,
  ],
  providers: [
    ViewerState,
    { provide: SLD_EDITOR_STORE, useFactory: () => inject(ViewerState).store },
    { provide: SLD_RUNTIME, useFactory: () => inject(ViewerState).runtime.asReadonly() },
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  encapsulation: ViewEncapsulation.None,
  // Fills its container, like the original's `className ?? 'h-full w-full'`.
  host: { class: 'sld-viewer-host' },
  template: `
    <div class="ole-root ole-viewer" [class.dark]="theme() === 'dark'">
      <div class="relative h-full w-full overflow-hidden">
      <div
        #host
        class="ole-canvas-root absolute inset-0 overflow-hidden"
        data-tool="pan"
        (click)="onClick($event)"
      >
        <svg class="ole-canvas-svg block h-full w-full" xmlns="http://www.w3.org/2000/svg">
          <g #group class="ole-viewport">
            <g sld-underlay-layer [underlay]="underlay()"></g>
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
            <g sld-runtime-overlay-layer></g>
          </g>
        </svg>
      </div>
    </div>
    </div>
  `,
})
export class SldViewerComponent implements OnInit {
  /** The drawing. Re-renders (and refits) when the reference changes. */
  readonly diagram = input.required<DiagramFile>();
  /** Live data. Omit for a static rendering — bindings then resolve to nothing. */
  readonly tags = input<TagSource | undefined>(undefined);
  /** Controlled selection. Omit to let `api.select` drive it. */
  readonly selectedIds = input<string[] | undefined>(undefined);
  /**
   * Controlled hover. `undefined` = follow the pointer; a string or `null`
   * pins the highlight (e.g. mirroring a hovered row in a host list).
   */
  readonly hoveredId = input<string | null | undefined>(undefined);
  /** `dark` sets the class on the viewer's own root, never on `<html>`. */
  readonly theme = input<Theme | undefined>(undefined);
  /** Fit on mount, on diagram change and on resize. Default true. */
  readonly fit = input<boolean>(true);
  /** Image drawn in world coordinates below the diagram. */
  readonly underlay = input<Underlay | null | undefined>(undefined);
  /**
   * Ids to mark (elements, buses, junctions and wires): each gets the class
   * `ole-highlight`. Independent of the selection, any number of ids.
   */
  readonly highlightIds = input<readonly string[] | undefined>(undefined);

  /** Click on a device, bus, junction or a device's label. */
  readonly elementClick = output<SldElementClick>();
  /** Pointer entered / left an element. */
  readonly elementHover = output<string | null>();
  /** Click on a wire (when no device, bus or junction is under the pointer). */
  readonly wireClick = output<SldElementClick>();
  /** Click on empty canvas. */
  readonly backgroundClick = output<void>();
  /** Emitted once per mount with the imperative API. */
  readonly ready = output<SldViewerApi>();

  private readonly state = inject(ViewerState);
  private readonly store = this.state.store;
  private readonly hostRef = viewChild.required<ElementRef<HTMLDivElement>>('host');
  private readonly groupRef = viewChild.required<ElementRef<SVGGElement>>('group');
  private viewport: ViewportHandle | null = null;
  /** True after a drag, so the click handler can tell a pan from a tap. */
  private panned = false;
  private appliedHover: string | null = null;
  private pointerHover: string | null = null;

  readonly api: SldViewerApi = {
    fit: () => {
      const host = this.hostRef().nativeElement;
      if (this.viewport) fitToContentWith(this.viewport, host);
    },
    focus: (id) => {
      const vp = this.viewport;
      if (!vp) return;
      const host = this.hostRef().nativeElement;
      const at = worldPositionOf(this.store.getState(), id);
      if (!at) return;
      const rect = host.getBoundingClientRect();
      const scale = Math.max(vp.getViewport().scale, FOCUS_MIN_SCALE);
      vp.setViewport({
        scale,
        tx: rect.width / 2 - scale * at[0],
        ty: rect.height / 2 - scale * at[1],
      });
    },
    select: (ids) => {
      if (this.selectedIds() !== undefined) return;
      this.store.getState().setSelection(ids);
    },
  };

  constructor() {
    const destroyRef = inject(DestroyRef);

    // Diagram changes after the first paint (the first is seeded in ngOnInit).
    effect(() => {
      const d = this.diagram();
      untracked(() => {
        if (this.store.getState().diagram !== d) this.store.getState().setDiagram(d);
      });
    });

    // Controlled selection. Tracks the diagram too: a diagram swap resets
    // the store's selection, which must then be re-applied.
    effect(() => {
      const ids = this.selectedIds();
      this.diagram();
      untracked(() => {
        if (ids !== undefined) this.store.getState().setSelection(ids);
      });
    });

    // Live data: subscribe to the diagram's tags and keep a resolved
    // snapshot, batching bursts of changes into one re-resolve per window.
    effect((onCleanup) => {
      const diagram = this.diagram();
      const tags = this.tags();
      const bindings = diagram.bindings ?? [];
      if (!tags || bindings.length === 0) {
        this.state.runtime.set(EMPTY_RUNTIME);
        return;
      }
      const units = unitsFor(diagram);
      const resolve = () => this.state.runtime.set({ props: resolveBindings(diagram, tags), units });
      untracked(resolve);
      let timer: number | null = null;
      const paths = Array.from(new Set(bindings.map((b) => b.tag)));
      const unsubscribe = tags.subscribe(paths, () => {
        // Trailing-edge throttle: the first change in a window schedules one
        // resolve; everything that arrives before it fires rides along.
        if (timer !== null) return;
        timer = window.setTimeout(() => {
          timer = null;
          resolve();
        }, UPDATE_THROTTLE_MS);
      });
      onCleanup(() => {
        unsubscribe();
        if (timer !== null) window.clearTimeout(timer);
      });
    });

    // Highlight marks: applied straight to the DOM after the layers rendered.
    effect((onCleanup) => {
      const ids = this.highlightIds();
      this.diagram();
      const raf = requestAnimationFrame(() => this.applyHighlight(ids ?? []));
      onCleanup(() => cancelAnimationFrame(raf));
    });

    // Controlled hover.
    effect(() => {
      const hovered = this.hoveredId();
      untracked(() => this.applyHover(hovered === undefined ? this.pointerHover : hovered));
    });

    afterNextRender(() => {
      const host = this.hostRef().nativeElement;
      // `shared: false` keeps this canvas off the editor's zoom bus.
      const viewport = createViewport(host, this.groupRef().nativeElement, undefined, { shared: false });
      this.viewport = viewport;
      const detachPan = this.installPan(host, viewport);
      const detachHover = this.installHover(host);
      let ro: ResizeObserver | null = null;
      if (this.fit() && typeof ResizeObserver !== 'undefined') {
        ro = new ResizeObserver(() => fitToContentWith(viewport, host));
        ro.observe(host);
      }
      this.ready.emit(this.api);
      destroyRef.onDestroy(() => {
        ro?.disconnect();
        detachHover();
        detachPan();
        viewport.destroy();
        this.viewport = null;
      });
    });

    // Initial fit + refit on diagram change. Retries a few frames because the
    // fit measures the rendered DOM, which may not be attached on frame one.
    effect((onCleanup) => {
      const fit = this.fit();
      this.diagram();
      if (!fit) return;
      let frames = FIT_RETRY_FRAMES;
      let raf = 0;
      const tick = () => {
        const host = this.hostRef().nativeElement;
        if (this.viewport && fitToContentWith(this.viewport, host)) return;
        if (--frames > 0) raf = requestAnimationFrame(tick);
      };
      raf = requestAnimationFrame(tick);
      onCleanup(() => cancelAnimationFrame(raf));
    });
  }

  ngOnInit(): void {
    // Seed synchronously, before the layers are created, so the first paint
    // already shows the diagram (an effect would flash an empty canvas).
    this.store.getState().setDiagram(this.diagram());
  }

  protected onClick(e: MouseEvent): void {
    // A drag that ended on the host still produces a click — swallow it.
    if (this.panned) {
      this.panned = false;
      return;
    }
    const id = hitElement(e.target) ?? hitElementLabel(e.target);
    if (id) {
      this.elementClick.emit({ id, event: e });
      return;
    }
    const wire = (e.target as Element | null)?.closest?.('[data-wire-id]')?.getAttribute('data-wire-id');
    if (wire) this.wireClick.emit({ id: wire, event: e });
    else this.backgroundClick.emit();
  }

  private applyHighlight(ids: readonly string[]): void {
    const host = this.hostRef().nativeElement;
    const want = new Set(ids);
    host.querySelectorAll('.ole-highlight').forEach((n) => n.classList.remove('ole-highlight'));
    if (!want.size) return;
    host.querySelectorAll('[data-element-id], [data-bus-id], [data-wire-id]').forEach((n) => {
      const id =
        n.getAttribute('data-wire-id') ??
        n.getAttribute('data-element-id') ??
        n.getAttribute('data-bus-id');
      if (id && want.has(id)) n.classList.add('ole-highlight');
    });
  }

  private applyHover(id: string | null): void {
    const host = this.hostRef().nativeElement;
    if (id === this.appliedHover) return;
    if (this.appliedHover) {
      host
        .querySelector(`[data-element-id="${cssEscape(this.appliedHover)}"]`)
        ?.classList.remove(HOVER_CLASS);
    }
    if (id) {
      host.querySelector(`[data-element-id="${cssEscape(id)}"]`)?.classList.add(HOVER_CLASS);
    }
    this.appliedHover = id;
  }

  /**
   * Hover highlight, pointer-driven by default (a class toggled straight on
   * the DOM, no change detection per move); pinned to `hoveredId` when the
   * host controls it. `elementHover` always reports the pointer.
   */
  private installHover(host: HTMLElement): () => void {
    const update = (id: string | null) => {
      if (id === this.pointerHover) return;
      this.pointerHover = id;
      this.elementHover.emit(id);
      if (this.hoveredId() === undefined) this.applyHover(id);
    };
    const onMove = (e: PointerEvent) => update(hitElement(e.target) ?? hitElementLabel(e.target));
    const onLeave = () => update(null);
    host.addEventListener('pointermove', onMove);
    host.addEventListener('pointerleave', onLeave);
    return () => {
      host.removeEventListener('pointermove', onMove);
      host.removeEventListener('pointerleave', onLeave);
      this.applyHover(null);
    };
  }

  /**
   * Left-button (or single-finger) drag pans. Middle-button and space+drag
   * pans, wheel zoom and pinch live in the shared viewport code.
   */
  private installPan(host: HTMLElement, viewport: ViewportHandle): () => void {
    let active: {
      pointerId: number;
      startX: number;
      startY: number;
      startTx: number;
      startTy: number;
      moved: boolean;
    } | null = null;

    const onDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      const vp = viewport.getViewport();
      active = { pointerId: e.pointerId, startX: e.clientX, startY: e.clientY, startTx: vp.tx, startTy: vp.ty, moved: false };
      this.panned = false;
    };
    const onMove = (e: PointerEvent) => {
      if (!active || e.pointerId !== active.pointerId) return;
      const dx = e.clientX - active.startX;
      const dy = e.clientY - active.startY;
      if (!active.moved) {
        if (Math.hypot(dx, dy) <= CLICK_THRESHOLD_PX) return;
        active.moved = true;
        this.panned = true;
        host.classList.add('ole-viewer-panning');
        try {
          host.setPointerCapture(e.pointerId);
        } catch {
          /* pointer may already be gone */
        }
      }
      viewport.setViewport({ tx: active.startTx + dx, ty: active.startTy + dy });
    };
    const onUp = (e: PointerEvent) => {
      if (!active || e.pointerId !== active.pointerId) return;
      if (host.hasPointerCapture?.(e.pointerId)) {
        try {
          host.releasePointerCapture(e.pointerId);
        } catch {
          /* ignore */
        }
      }
      host.classList.remove('ole-viewer-panning');
      active = null;
    };
    host.addEventListener('pointerdown', onDown);
    host.addEventListener('pointermove', onMove);
    host.addEventListener('pointerup', onUp);
    host.addEventListener('pointercancel', onUp);
    return () => {
      host.removeEventListener('pointerdown', onDown);
      host.removeEventListener('pointermove', onMove);
      host.removeEventListener('pointerup', onUp);
      host.removeEventListener('pointercancel', onUp);
      host.classList.remove('ole-viewer-panning');
    };
  }
}
