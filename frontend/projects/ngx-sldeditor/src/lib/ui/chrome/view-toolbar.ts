/**
 * Port of the React original's `components/ViewToolbar.tsx`: the bottom-right
 * view toolbar (zoom − / % / +, fit, grid, label settings, checks) and the
 * `ViewMenuButton` that stands in for it inside the unified bottom bar at
 * `dense` and below.
 *
 * Same DOM and class strings as the original. Each of the original's small
 * function components (ZoomOutBtn, FitBtn, LabelControls …) is a component
 * whose host is `display: contents`, so the rendered tree matches.
 *
 * Platform differences: zoom steps go down to 2 % (`chrome-logic`
 * ZOOM_STEPS / MIN_SCALE); the grid's default follows `features.grid` until
 * the user toggles it; `G` honours `features.keyboardShortcuts`;
 * `features.diagramTypeSwitch` / `features.health` hide the drawing-type
 * picker / the checks button; and the bar also moves aside for
 * `--ole-right-inset`, as the original's comment says host side panels
 * should (its own style omitted the variable).
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  afterRenderEffect,
  computed,
  inject,
  input,
  signal,
} from '@angular/core';
import { Grid2x2, Maximize2, Minus, MoreHorizontal, Plus, Type } from 'lucide';
import { fitToContent } from '../../core/canvas/fit-to-content';
import { getViewportApi } from '../../core/canvas/viewport-bus';
import { getScale, subscribeScale } from '../../core/canvas/zoom-bus';
import { barAtLeast } from '../../core/hooks/bottom-bar';
import {
  LABEL_FONT_SIZE,
  LABEL_FONT_SIZE_MAX,
  LABEL_FONT_SIZE_MIN,
  resolveLabelFontSize,
} from '../../core/lib/element-labels';
import { isTypingKeyEvent } from '../../core/lib/text-entry';
import {
  diagramTypeOf,
  type DiagramType,
  type LabelMode,
  type SymbolStandard,
} from '../../core/model';
import type { EditorState } from '../../core/store';
import type { StoreApi } from 'zustand/vanilla';
import { SldEditorContext } from '../editor/editor-context';
import { SldReportBarWidth } from '../editor/report-bar-width.directive';
import { SldI18n } from '../i18n/i18n.service';
import { SldHealthControls, SldHealthMenuBtn } from '../panels/health-panel';
import { buttonVariants, cn } from '../shared/cn';
import { SldIconDirective } from '../shared/icon.component';
import { SldTooltip } from '../shared/tooltip';
import { SldUpwardPopover } from '../shared/upward-popover';
import { injectEditorStore, select } from '../store/store-signal';
import {
  MAX_SCALE,
  MIN_SCALE,
  clamp,
  nextLabelSize,
  nextZoomIn,
  nextZoomOut,
  readGrid,
  writeGrid,
} from './chrome-logic';

const CONTENTS = { style: 'display: contents' };
const ICON_BTN = buttonVariants('ghost', 'icon');

// ------------------------------------------------------------------ helpers

function canvasRoot(ctx: SldEditorContext): HTMLElement | null {
  return (
    ctx.root()?.querySelector<HTMLElement>('.ole-canvas-root') ??
    document.querySelector<HTMLElement>('.ole-canvas-root')
  );
}

/** Apply a target scale, anchored at the canvas viewport center. */
function zoomTo(ctx: SldEditorContext, target: number): void {
  const api = getViewportApi();
  const root = canvasRoot(ctx);
  if (!api || !root) return;
  const rect = root.getBoundingClientRect();
  const cx = rect.width / 2;
  const cy = rect.height / 2;
  const vp = api.getViewport();
  const next = clamp(target, MIN_SCALE, MAX_SCALE);
  const ratio = next / vp.scale;
  api.setViewport({
    tx: cx - (cx - vp.tx) * ratio,
    ty: cy - (cy - vp.ty) * ratio,
    scale: next,
  });
}

function setLabelMode(store: StoreApi<EditorState>, next: LabelMode): void {
  store.getState().dispatch((d) => {
    const meta = { ...(d.meta ?? {}), labelMode: next };
    return { ...d, meta };
  });
}

/**
 * Write the document's label size. The default drops the field entirely rather
 * than storing a 7 — diagrams that never touched the setting keep serializing
 * exactly as they did before it existed.
 */
function setLabelFontSize(store: StoreApi<EditorState>, next: number): void {
  store.getState().dispatch((d) => {
    const meta = { ...(d.meta ?? {}) };
    if (next === LABEL_FONT_SIZE) delete meta.labelFontSize;
    else meta.labelFontSize = next;
    return { ...d, meta };
  });
}

/**
 * Write the document's symbol standard. `iec` drops the field rather than
 * storing the word, so a drawing that never touched the setting keeps
 * serialising exactly as it did before the setting existed.
 */
function setSymbolStandard(store: StoreApi<EditorState>, next: SymbolStandard): void {
  store.getState().dispatch((d) => {
    const meta = { ...(d.meta ?? {}) };
    if (next === 'iec') delete meta.symbolStandard;
    else meta.symbolStandard = next;
    return { ...d, meta };
  });
}

/**
 * Grid state + side effects (the original's `useGridState`). Lives wherever
 * the view menu is mounted (the standalone ViewToolbar at wider widths, or the
 * embedded ViewMenuButton at dense+). Owns the keyboard `G` shortcut so it
 * works regardless of whether the popover happens to be open.
 * Must run in an injection context.
 *
 * Both the toolbar and the view menu button hold one; the choice is shared
 * (one editor per page) and only the mounted, visible one (`active`) owns
 * the `G` key, so a mode switch never double-toggles or shows a stale state.
 */
const gridChoice = signal<boolean | null>(null);
let gridChoiceRead = false;

function createGridState(ctx: SldEditorContext, active: () => boolean = () => true) {
  /** The user's stored choice (null = on, the original's default).
   *  `features.grid: false` turns the grid off and hides its button. */
  if (!gridChoiceRead) {
    gridChoiceRead = true;
    gridChoice.set(readGrid());
  }
  const choice = gridChoice;
  const grid = computed(() => ctx.feature('grid') && (choice() ?? true));
  const toggle = () => {
    const next = !grid();
    choice.set(next);
    writeGrid(next);
  };
  afterRenderEffect(() => {
    const on = grid();
    canvasRoot(ctx)?.classList.toggle('hide-grid', !on);
  });
  const onKey = (e: KeyboardEvent) => {
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.key !== 'g' && e.key !== 'G') return;
    if (isTypingKeyEvent(e)) return;
    if (!ctx.feature('keyboardShortcuts') || !ctx.feature('grid')) return;
    if (!active()) return;
    e.preventDefault();
    toggle();
  };
  window.addEventListener('keydown', onKey);
  inject(DestroyRef).onDestroy(() => window.removeEventListener('keydown', onKey));
  return { grid, toggle };
}

/** `[class]` for a segmented-control option. */
function segClass(on: boolean): string {
  return cn(
    // No truncation: the popover is shrink-to-fit, so a long
    // translation widens the menu instead of ellipsing "ID + params".
    'h-7 flex-1 whitespace-nowrap px-1.5 text-[11px] transition-colors',
    on
      ? 'bg-primary text-primary-foreground'
      : 'text-muted-foreground hover:bg-accent hover:text-accent-foreground',
  );
}

// ------------------------------------------------------------- buttons

/** Shared tooltip markup: bold title + muted hint. */
const TIP_TEMPLATE = `
  <ng-template #tip>
    <div class="space-y-0.5">
      <div class="font-medium">{{ i18n.t(title) }}</div>
      <div class="text-muted-foreground">{{ i18n.t(hint) }}</div>
    </div>
  </ng-template>
`;

@Component({
  selector: 'sld-vt-zoom-out',
  imports: [SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <button
      type="button"
      [class]="cls"
      [attr.aria-label]="i18n.t('view.zoomOut')"
      [sldTooltip]="tip"
      (click)="zoomOut()"
    >
      <svg [sldIcon]="Minus"></svg>
    </button>
    ${TIP_TEMPLATE}
  `,
})
export class SldZoomOutBtn {
  protected readonly i18n = inject(SldI18n);
  private readonly ctx = inject(SldEditorContext);
  protected readonly cls = ICON_BTN;
  protected readonly Minus = Minus;
  protected readonly title = 'view.zoomOut';
  protected readonly hint = 'view.zoomOutHint';
  protected zoomOut(): void {
    const api = getViewportApi();
    if (!api) return;
    zoomTo(this.ctx, nextZoomOut(api.getViewport().scale));
  }
}

@Component({
  selector: 'sld-vt-zoom-in',
  imports: [SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <button
      type="button"
      [class]="cls"
      [attr.aria-label]="i18n.t('view.zoomIn')"
      [sldTooltip]="tip"
      (click)="zoomIn()"
    >
      <svg [sldIcon]="Plus"></svg>
    </button>
    ${TIP_TEMPLATE}
  `,
})
export class SldZoomInBtn {
  protected readonly i18n = inject(SldI18n);
  private readonly ctx = inject(SldEditorContext);
  protected readonly cls = ICON_BTN;
  protected readonly Plus = Plus;
  protected readonly title = 'view.zoomIn';
  protected readonly hint = 'view.zoomInHint';
  protected zoomIn(): void {
    const api = getViewportApi();
    if (!api) return;
    zoomTo(this.ctx, nextZoomIn(api.getViewport().scale));
  }
}

@Component({
  selector: 'sld-vt-zoom-display',
  imports: [SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <button
      type="button"
      class="min-w-12 rounded-md px-2 py-1 text-center text-xs tabular-nums text-muted-foreground hover:bg-accent hover:text-accent-foreground"
      [attr.aria-label]="i18n.t('view.reset')"
      [sldTooltip]="tip"
      (click)="reset()"
    >
      {{ percent() }}%
    </button>
    <ng-template #tip>
      <div class="space-y-0.5">
        <div class="font-medium">{{ i18n.t('view.reset') }}</div>
        <div class="text-muted-foreground">{{ i18n.t('view.current', { z: percent() }) }}</div>
      </div>
    </ng-template>
  `,
})
export class SldZoomDisplayBtn {
  protected readonly i18n = inject(SldI18n);
  private readonly ctx = inject(SldEditorContext);
  private readonly scale = signal(getScale());
  protected readonly percent = computed(() => Math.round(this.scale() * 100));
  constructor() {
    inject(DestroyRef).onDestroy(subscribeScale((s) => this.scale.set(s)));
  }
  protected reset(): void {
    zoomTo(this.ctx, 1);
  }
}

@Component({
  selector: 'sld-vt-fit',
  imports: [SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <button
      type="button"
      [class]="cls"
      [attr.aria-label]="i18n.t('view.fit')"
      [sldTooltip]="tip"
      (click)="fit()"
    >
      <svg [sldIcon]="Maximize2"></svg>
    </button>
    ${TIP_TEMPLATE}
  `,
})
export class SldFitBtn {
  protected readonly i18n = inject(SldI18n);
  protected readonly cls = ICON_BTN;
  protected readonly Maximize2 = Maximize2;
  protected readonly title = 'view.fit';
  protected readonly hint = 'view.fitHint';
  protected fit(): void {
    fitToContent();
  }
}

@Component({
  selector: 'sld-vt-grid',
  imports: [SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <button
      type="button"
      [class]="cls()"
      [attr.aria-label]="grid() ? i18n.t('view.gridHideAria') : i18n.t('view.gridShowAria')"
      [attr.aria-pressed]="grid()"
      [sldTooltip]="tip"
      (click)="toggle()"
    >
      <svg [sldIcon]="Grid2x2"></svg>
    </button>
    <ng-template #tip>
      <div class="space-y-0.5">
        <div>
          <span class="font-medium">{{ grid() ? i18n.t('view.gridHide') : i18n.t('view.gridShow') }}</span>
          <span class="ml-1.5 text-muted-foreground">{{ i18n.t('view.gridHotkey') }}</span>
        </div>
        <div class="text-muted-foreground">
          {{ grid() ? i18n.t('view.gridHideHint') : i18n.t('view.gridShowHint') }}
        </div>
      </div>
    </ng-template>
  `,
})
export class SldGridBtn {
  protected readonly i18n = inject(SldI18n);
  readonly grid = input.required<boolean>();
  readonly toggleFn = input.required<() => void>({ alias: 'toggle' });
  protected readonly Grid2x2 = Grid2x2;
  protected readonly cls = computed(() =>
    buttonVariants('ghost', 'icon', cn(!this.grid() && 'text-muted-foreground/60')),
  );
  protected toggle(): void {
    this.toggleFn()();
  }
}

// ------------------------------------------------------------ controls

/**
 * Label settings panel — visibility mode + type size for the whole document.
 *
 * Both live together because they answer the same question ("what do the
 * labels look like on this drawing"), and because the mode used to be a bare
 * cycling icon whose current state was only visible in a tooltip. Spelling the
 * three modes out as a segmented control makes the state legible and leaves an
 * obvious home for the size stepper.
 *
 * Rendered inline in the dense view menu and inside `LabelMenuBtn`'s popover
 * on the wide toolbar — never nested inside another popover.
 */
@Component({
  selector: 'sld-vt-label-controls',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <div class="flex flex-col gap-1.5 px-1.5 py-1">
      <div class="text-[11px] font-medium text-muted-foreground">
        {{ i18n.t('view.label') }}
      </div>
      <div class="flex overflow-hidden rounded-md border border-border/60">
        @for (o of options(); track o.value) {
          <button
            type="button"
            [attr.aria-pressed]="labelMode() === o.value"
            [class]="seg(labelMode() === o.value)"
            (click)="setMode(o.value)"
          >
            {{ o.label }}
          </button>
        }
      </div>
      <div class="flex items-center justify-between gap-2">
        <span class="text-[11px] text-muted-foreground">
          {{ i18n.t('view.labelSize') }}
        </span>
        <div class="flex items-center gap-1">
          <button
            type="button"
            [attr.aria-label]="i18n.t('view.labelSizeSmaller')"
            [disabled]="size() <= MIN"
            (click)="step(-1)"
            class="h-7 w-7 rounded-md border border-border/60 text-[13px] leading-none text-muted-foreground hover:bg-accent disabled:pointer-events-none disabled:opacity-40"
          >
            −
          </button>
          <button
            type="button"
            [attr.aria-label]="i18n.t('view.labelSizeReset')"
            (click)="reset()"
            class="w-9 rounded-md py-1 text-center font-mono text-[11px] tabular-nums hover:bg-accent hover:text-accent-foreground"
          >
            {{ size() }}
          </button>
          <button
            type="button"
            [attr.aria-label]="i18n.t('view.labelSizeLarger')"
            [disabled]="size() >= MAX"
            (click)="step(1)"
            class="h-7 w-7 rounded-md border border-border/60 text-[13px] leading-none text-muted-foreground hover:bg-accent disabled:pointer-events-none disabled:opacity-40"
          >
            +
          </button>
        </div>
      </div>
    </div>
  `,
})
export class SldLabelControls {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  protected readonly MIN = LABEL_FONT_SIZE_MIN;
  protected readonly MAX = LABEL_FONT_SIZE_MAX;
  protected readonly seg = segClass;
  protected readonly labelMode = select<LabelMode>((s) => s.diagram.meta?.labelMode ?? 'all');
  protected readonly size = select((s) => resolveLabelFontSize(s.diagram.meta?.labelFontSize));
  protected readonly options = computed<{ value: LabelMode; label: string }[]>(() => [
    { value: 'off', label: this.i18n.t('view.labelOff') },
    { value: 'id', label: this.i18n.t('view.labelId') },
    { value: 'all', label: this.i18n.t('view.labelAll') },
  ]);
  protected setMode(m: LabelMode): void {
    setLabelMode(this.store, m);
  }
  protected step(dir: 1 | -1): void {
    const cur = resolveLabelFontSize(this.store.getState().diagram.meta?.labelFontSize);
    setLabelFontSize(this.store, nextLabelSize(cur, dir));
  }
  protected reset(): void {
    setLabelFontSize(this.store, LABEL_FONT_SIZE);
  }
}

/**
 * Graphical-standard picker for the whole document.
 *
 * The hint is not decoration. Users reach a standard switch expecting it to
 * redraw their sheet and fear it will disturb the wiring; saying plainly that
 * only the drawing changes is what makes it safe to try.
 */
@Component({
  selector: 'sld-vt-standard-controls',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <div class="flex flex-col gap-1.5 px-1.5 py-1">
      <div class="text-[11px] font-medium text-muted-foreground">
        {{ i18n.t('view.standard') }}
      </div>
      <div class="flex overflow-hidden rounded-md border border-border/60">
        @for (o of options(); track o.value) {
          <button
            type="button"
            [attr.aria-pressed]="standard() === o.value"
            [class]="seg(standard() === o.value)"
            (click)="set(o.value)"
          >
            {{ o.label }}
          </button>
        }
      </div>
      <div class="max-w-[210px] text-[10px] leading-snug text-muted-foreground">
        {{ i18n.t('view.standardHint') }}
      </div>
    </div>
  `,
})
export class SldStandardControls {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  protected readonly seg = segClass;
  protected readonly standard = select<SymbolStandard>((s) => s.diagram.meta?.symbolStandard ?? 'iec');
  protected readonly options = computed<{ value: SymbolStandard; label: string }[]>(() => [
    { value: 'iec', label: this.i18n.t('view.standardIec') },
    { value: 'ansi', label: this.i18n.t('view.standardAnsi') },
  ]);
  protected set(v: SymbolStandard): void {
    setSymbolStandard(this.store, v);
  }
}

/**
 * Drawing-type picker for the whole document: single-line diagram or circuit
 * diagram. Same pattern as `StandardControls`, and the hint does the same job
 * — a user switching the type of a drawing they have worked on needs to hear
 * that nothing on it will move before they dare to press it.
 */
@Component({
  selector: 'sld-vt-diagram-type-controls',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <div class="flex flex-col gap-1.5 px-1.5 py-1">
      <div class="text-[11px] font-medium text-muted-foreground">
        {{ i18n.t('view.diagramType') }}
      </div>
      <div class="flex overflow-hidden rounded-md border border-border/60">
        @for (o of options(); track o.value) {
          <button
            type="button"
            [attr.aria-pressed]="type() === o.value"
            [class]="seg(type() === o.value)"
            (click)="set(o.value)"
          >
            {{ o.label }}
          </button>
        }
      </div>
      <div class="max-w-[210px] text-[10px] leading-snug text-muted-foreground">
        {{ i18n.t('view.diagramTypeHint') }}
      </div>
    </div>
  `,
})
export class SldDiagramTypeControls {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  protected readonly seg = segClass;
  protected readonly type = select<DiagramType>((s) => diagramTypeOf(s.diagram));
  protected readonly options = computed<{ value: DiagramType; label: string }[]>(() => [
    { value: 'sld', label: this.i18n.t('view.diagramTypeSld') },
    { value: 'circuit', label: this.i18n.t('view.diagramTypeCircuit') },
  ]);
  protected set(v: DiagramType): void {
    if (this.type() !== v) this.store.getState().setDiagramType(v);
  }
}

/** Popover trigger wrapping `LabelControls` for the wide (icon-row) toolbar. */
@Component({
  selector: 'sld-vt-label-menu',
  imports: [
    SldIconDirective,
    SldTooltip,
    SldUpwardPopover,
    SldLabelControls,
    SldDiagramTypeControls,
    SldStandardControls,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <sld-upward-popover [open]="open()" (openChange)="open.set($event)">
      <button
        trigger
        type="button"
        [class]="cls()"
        [attr.aria-label]="i18n.t('view.label')"
        [attr.aria-expanded]="open()"
        [sldTooltip]="tip"
        (click)="open.set(!open())"
      >
        <svg [sldIcon]="Type"></svg>
      </button>
      <sld-vt-label-controls />
      @if (ctx.feature('diagramTypeSwitch')) {
        <div aria-hidden="true" class="my-1 h-px bg-border"></div>
        <sld-vt-diagram-type-controls />
      }
      <div aria-hidden="true" class="my-1 h-px bg-border"></div>
      <sld-vt-standard-controls />
    </sld-upward-popover>
    ${TIP_TEMPLATE}
  `,
})
export class SldLabelMenuBtn {
  protected readonly i18n = inject(SldI18n);
  protected readonly ctx = inject(SldEditorContext);
  protected readonly Type = Type;
  protected readonly title = 'view.label';
  protected readonly hint = 'view.labelHint';
  protected readonly open = signal(false);
  private readonly labelMode = select<LabelMode>((s) => s.diagram.meta?.labelMode ?? 'all');
  protected readonly cls = computed(() =>
    buttonVariants('ghost', 'icon', cn(this.labelMode() === 'off' && 'text-muted-foreground/60')),
  );
}

// -------------------------------------------------------- view menu button

/**
 * View menu collapsed into a single popover trigger. Designed to be embedded
 * inline inside another bar (no outer positioning). Used by the floating
 * toolbar at `dense` and below, where it stands in for the standalone
 * ViewToolbar.
 *
 * `stacked` switches the trigger to the unified-bar's tab-bar look (icon on
 * top, label below) so it matches the other phone-class buttons.
 */
@Component({
  selector: 'sld-view-menu-button',
  imports: [
    SldIconDirective,
    SldTooltip,
    SldUpwardPopover,
    SldZoomDisplayBtn,
    SldZoomOutBtn,
    SldZoomInBtn,
    SldFitBtn,
    SldGridBtn,
    SldLabelControls,
    SldDiagramTypeControls,
    SldStandardControls,
    SldHealthControls,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    <sld-upward-popover [open]="menuOpen()" (openChange)="menuOpen.set($event)">
      @if (stacked()) {
        <button
          trigger
          type="button"
          [attr.aria-label]="i18n.t('view.menu')"
          [attr.aria-pressed]="menuOpen()"
          [class]="stackedCls()"
          [sldTooltip]="tip"
          (click)="menuOpen.set(!menuOpen())"
        >
          <svg [sldIcon]="MoreHorizontal" class="size-4"></svg>
          <span class="max-w-full truncate">{{ i18n.t('view.menu') }}</span>
        </button>
      } @else {
        <button
          trigger
          type="button"
          [class]="iconCls"
          [attr.aria-label]="i18n.t('view.menu')"
          [attr.aria-pressed]="menuOpen()"
          [sldTooltip]="tip"
          (click)="menuOpen.set(!menuOpen())"
        >
          <svg [sldIcon]="MoreHorizontal"></svg>
        </button>
      }
      <div class="flex flex-col gap-0.5">
        <sld-vt-zoom-display />
        <div class="flex items-center gap-0.5">
          <sld-vt-zoom-out />
          <sld-vt-zoom-in />
        </div>
        <div aria-hidden="true" class="my-1 h-px bg-border"></div>
        <div class="flex items-center gap-0.5">
          <sld-vt-fit />
          @if (ctx.feature('grid')) {
            <sld-vt-grid [grid]="gridState.grid()" [toggle]="gridState.toggle" />
          }
        </div>
        <!-- Inline rather than a nested popover — this menu already opens
             upward, and a second layer on top of it would cover its own
             trigger row. -->
        <div aria-hidden="true" class="my-1 h-px bg-border"></div>
        <sld-vt-label-controls />
        @if (ctx.feature('diagramTypeSwitch')) {
          <div aria-hidden="true" class="my-1 h-px bg-border"></div>
          <sld-vt-diagram-type-controls />
        }
        <div aria-hidden="true" class="my-1 h-px bg-border"></div>
        <sld-vt-standard-controls />
        @if (ctx.feature('health')) {
          <div aria-hidden="true" class="my-1 h-px bg-border"></div>
          <sld-health-controls />
        }
      </div>
    </sld-upward-popover>
    ${TIP_TEMPLATE}
  `,
})
export class SldViewMenuButton {
  readonly stacked = input<boolean>(false);
  protected readonly i18n = inject(SldI18n);
  protected readonly ctx = inject(SldEditorContext);
  protected readonly MoreHorizontal = MoreHorizontal;
  protected readonly title = 'view.menu';
  protected readonly hint = 'view.menuHint';
  protected readonly iconCls = ICON_BTN;
  protected readonly menuOpen = signal(false);
  protected readonly gridState = createGridState(this.ctx);
  protected readonly stackedCls = computed(() =>
    cn(
      'flex h-12 w-12 flex-col items-center justify-center gap-0.5 rounded-md text-[10px] font-medium leading-tight transition-colors',
      this.menuOpen()
        ? 'bg-primary text-primary-foreground'
        : 'text-muted-foreground hover:bg-accent hover:text-accent-foreground',
    ),
  );
}

// ------------------------------------------------------------ view toolbar

/**
 * Bottom-right view toolbar. Above `dense` it renders an expanded row with
 * explicit zoom controls. At `dense` and below it renders nothing — its
 * content is the ViewMenuButton embedded in the unified floating toolbar so
 * the chrome stays on a single line. In read-only mode the floating toolbar
 * isn't rendered, so this bar stays visible in every mode to preserve
 * on-screen zoom/fit buttons.
 */
@Component({
  selector: 'sld-view-toolbar',
  imports: [
    SldReportBarWidth,
    SldZoomOutBtn,
    SldZoomDisplayBtn,
    SldZoomInBtn,
    SldFitBtn,
    SldGridBtn,
    SldLabelMenuBtn,
    SldHealthMenuBtn,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: CONTENTS,
  template: `
    @if (readOnly() || !dense()) {
      <!-- z-50, not z-20: this container is its own stacking context, so the
           Labels popover can never escape it however high the popover's own
           z-index is. An embedding app that parks floating chrome over the
           bottom-right corner would otherwise cover that popover. A toolbar's
           transient menu has to win over ambient host decoration. Host side
           panels move this toolbar aside via --ole-right-inset. -->
      <div
        sldReportBarWidth="right"
        class="absolute z-50"
        style="bottom: calc(0.75rem + var(--ole-bottom-inset, 0px) + var(--ole-safe-bottom, 0px)); right: calc(0.75rem + var(--ole-right-inset, 0px) + var(--ole-safe-right, 0px))"
      >
        <div class="ole-glass flex items-center gap-0.5 rounded-2xl border border-border p-1.5 shadow-sm">
          <sld-vt-zoom-out />
          @if (!hidePercentPill()) {
            <sld-vt-zoom-display />
          }
          <sld-vt-zoom-in />
          <div aria-hidden="true" class="mx-1 h-4 w-px bg-border"></div>
          <sld-vt-fit />
          @if (ctx.feature('grid')) {
            <sld-vt-grid [grid]="gridState.grid()" [toggle]="gridState.toggle" />
          }
          <!-- Label settings mutate the document — omit them in view-only mode. -->
          @if (!readOnly()) {
            <sld-vt-label-menu />
            @if (ctx.feature('health')) {
              <sld-health-menu-btn />
            }
          }
        </div>
      </div>
    }
  `,
})
export class SldViewToolbar {
  protected readonly ctx = inject(SldEditorContext);
  protected readonly readOnly = select((s) => s.readOnly);
  protected readonly dense = computed(() => barAtLeast(this.ctx.barMode(), 'dense'));
  // The zoom-% pill goes as soon as the bottom row is short of room — the
  // same step that drops the main toolbar's labels.
  protected readonly hidePercentPill = computed(() => barAtLeast(this.ctx.barMode(), 'tight'));
  // Grid state lives here for the bar's lifetime (the original mounted it in
  // ViewToolbarExpanded; dense mode hands it to the ViewMenuButton).
  protected readonly gridState = createGridState(
    this.ctx,
    () => this.readOnly() || !this.dense(),
  );
}
