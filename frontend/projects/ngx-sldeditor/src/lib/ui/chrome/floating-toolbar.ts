/**
 * `<sld-floating-toolbar>` — port of the original's
 * `components/FloatingToolbar.tsx`: the bottom-centre glass pill with the
 * tools (Select V, Pan H | Busbar B, Junction J, Place P, Wire W | Draw ▾ |
 * Undo, Redo | Layout ▾), and the tool-hint pill (or a result notice) above
 * it. Same DOM, classes, tooltips, hotkey badges and bottom-row fit.
 *
 * Feature flags: `toolRail` (the bar itself), `statusBar` (the tool-hint
 * pill), `undoRedo` (the undo / redo buttons), `annotations` + `tools` (which
 * tools are offered), `outline` / `viewControls` (the entry points folded into
 * the unified bar at the `dense` width).
 */

import { NgTemplateOutlet } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import {
  ChevronDown,
  Clipboard,
  Copy,
  Hash,
  LayoutGrid,
  ListTree,
  MoreHorizontal,
  Redo2,
  Scissors,
  Undo2,
  Wand2,
} from 'lucide';
import { barAtLeast, barCenter } from '../../core/hooks/bottom-bar';
import { useNotice } from '../../core/hooks/use-notice';
import { usePanels } from '../../core/hooks/use-panels';
import { isCircuitDiagram } from '../../core/model';
import { SldEditorContext } from '../editor/editor-context';
import { SldReportBarWidth } from '../editor/report-bar-width.directive';
import { SldI18n } from '../i18n/i18n.service';
import { cn } from '../shared/cn';
import { SldIconDirective, type SldIcon } from '../shared/icon.component';
import { SldTooltip } from '../shared/tooltip';
import { SldUpwardPopover } from '../shared/upward-popover';
import { fromStore, injectEditorStore, select, shallowEqual } from '../store/store-signal';
import { SldViewMenuButton } from './view-toolbar';
import {
  BAR_TOOLS,
  DRAWING_TOOLS,
  DRAW_GLYPH,
  layoutActions,
  presentTool,
  sameHintInput,
  toolHint,
  toolHintInput,
  type ToolDef,
} from './chrome-logic';

/** Tools the original renders icon-only on the full bar. */
const ICON_ONLY = new Set(['select', 'pan', 'junction']);

// ---------------------------------------------------------------- button

/**
 * Toolbar button: icon + label, with a small hotkey hint pinned to the
 * top-left corner. Active = filled (primary). Disabled = dimmed.
 *
 * `stacked` is the phone-class variant — icon on top, label underneath,
 * no hotkey badge (touch users don't have a keyboard). Used by the unified
 * bottom bar at `dense` and below to look like an iOS/Material tab bar.
 */
@Component({
  selector: 'sld-toolbar-button',
  imports: [SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'contents' },
  template: `
    <ng-template #tip>
      <div class="space-y-0.5">
        <div>
          <span class="font-medium">{{ label() }}</span>
          @if (hotkey()) {
            <span class="ml-1.5 text-muted-foreground">{{ hotkey() }}</span>
          }
        </div>
        @if (description()) {
          <div class="text-muted-foreground">{{ description() }}</div>
        }
      </div>
    </ng-template>
    <button
      type="button"
      [sldTooltip]="tip"
      [sldTooltipDisabled]="disabled() || suppressTooltip()"
      [disabled]="disabled()"
      [attr.aria-label]="label()"
      [attr.aria-pressed]="active() ?? null"
      [attr.aria-haspopup]="hasMenu() ? 'menu' : null"
      [attr.aria-expanded]="hasMenu() ? !!expanded() : null"
      [class]="btnClass()"
      (click)="press.emit()"
    >
      <span class="relative inline-flex shrink-0">
        @if (isDrawGlyph()) {
          <!-- Square + circle, overlapping. Deliberately not lucide's Shapes
               (the Place tool's icon) and not a pencil, which would promise
               freehand drawing this editor does not do. -->
          <svg
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            stroke-width="1.5"
            stroke-linejoin="round"
            class="size-4"
            aria-hidden="true"
          >
            <rect x="1.25" y="1.25" width="8.5" height="8.5" rx="1" />
            <circle cx="10.5" cy="10.5" r="4.25" />
          </svg>
        } @else {
          <svg [sldIcon]="icon()" class="size-4"></svg>
        }
        @if (hasMenu() && (iconOnly() || stacked())) {
          <span aria-hidden="true" [class]="caretClass()"></span>
        }
        @if (hotkey() && !stacked()) {
          <span aria-hidden="true" [class]="hotkeyClass()">{{ hotkey() }}</span>
        }
      </span>
      @if (stacked()) {
        <span class="max-w-full truncate">{{ label() }}</span>
      } @else if (!iconOnly()) {
        <span>{{ label() }}</span>
        @if (hasMenu()) {
          <svg [sldIcon]="ChevronDown" [class]="chevronClass()"></svg>
        }
      }
    </button>
  `,
})
export class SldToolbarButton {
  readonly icon = input.required<SldIcon>();
  readonly label = input.required<string>();
  readonly hotkey = input<string | undefined>(undefined);
  readonly active = input<boolean | undefined>(undefined);
  readonly disabled = input<boolean>(false);
  readonly iconOnly = input<boolean>(false);
  readonly stacked = input<boolean>(false);
  readonly description = input<string | undefined>(undefined);
  /** Draw the corner caret that says "this one opens a menu" — the same cue
   *  Figma uses for its grouped tools. Without it a collapsed cluster looks
   *  like a plain tool and the other four are simply gone. */
  readonly hasMenu = input<boolean>(false);
  readonly expanded = input<boolean>(false);
  /** Hold the tooltip back while this button's own menu is open: the two
   *  occupy the same band above the bar and the tooltip lands on top of the
   *  items you are trying to read. */
  readonly suppressTooltip = input<boolean>(false);
  readonly press = output<void>();

  protected readonly ChevronDown = ChevronDown;
  protected readonly isDrawGlyph = computed(() => this.icon() === DRAW_GLYPH);

  protected readonly btnClass = computed(() => {
    const stacked = this.stacked();
    const active = this.active();
    return cn(
      'rounded-md font-medium transition-colors',
      stacked
        ? 'flex h-12 w-12 flex-col items-center justify-center gap-0.5 text-[10px] leading-tight'
        : 'flex h-9 items-center gap-1.5 text-xs',
      !stacked && (this.iconOnly() ? 'w-9 justify-center' : 'px-2.5'),
      active
        ? 'bg-primary text-primary-foreground'
        : 'text-muted-foreground hover:bg-accent hover:text-accent-foreground',
      this.disabled() && 'pointer-events-none opacity-40',
    );
  });
  protected readonly caretClass = computed(() =>
    cn(
      'pointer-events-none absolute -bottom-[3px] -right-[3px] border-b-[3px] border-l-[3px] border-b-current border-l-transparent',
      this.active() ? 'text-primary-foreground/70' : 'text-muted-foreground/60',
    ),
  );
  protected readonly hotkeyClass = computed(() =>
    cn(
      'pointer-events-none absolute -right-1.5 -top-1.5 rounded-sm px-1 font-mono text-[8px] leading-[1.1]',
      this.active()
        ? 'bg-primary-foreground/20 text-primary-foreground/85'
        : 'bg-foreground/10 text-muted-foreground',
    ),
  );
  protected readonly chevronClass = computed(() =>
    cn('-ml-0.5 size-3 shrink-0', this.active() ? 'opacity-70' : 'opacity-50'),
  );
}

/** The original's `PopoverItem` classes. */
export function popoverItemClass(active?: boolean, disabled?: boolean): string {
  return cn(
    'flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4',
    active && 'bg-accent/60 font-medium text-accent-foreground',
    disabled && 'pointer-events-none text-muted-foreground opacity-60 hover:bg-transparent',
  );
}

// --------------------------------------------------------------- toolbar

type Segment =
  | { kind: 'tools'; tools: ToolDef[] }
  | { kind: 'draw' }
  | { kind: 'undo' }
  | { kind: 'layout' };

@Component({
  selector: 'sld-floating-toolbar',
  imports: [
    NgTemplateOutlet,
    SldToolbarButton,
    SldUpwardPopover,
    SldIconDirective,
    SldReportBarWidth,
    SldViewMenuButton,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  // Only the bar itself takes the pointer. The column around it (the hint
  // pill, the gap, the width the hint adds beside the bar) sits over the
  // canvas, and a wire dragged onto a pin underneath must land on the pin.
  host: {
    '[class]': 'hostClass()',
    '[style.bottom]': '"calc(0.75rem + var(--ole-bottom-inset, 0px) + var(--ole-safe-bottom, 0px))"',
    '[style.left.px]': 'center()',
    '[style.max-width]': 'unified() ? "calc(100% - 16px)" : null',
  },
  template: `
    @if (notice()) {
      <!-- A result notice wins over the tool hint, at every width. -->
      <div
        role="status"
        class="ole-glass pointer-events-none flex items-center rounded-full border border-border px-3 py-1 text-xs text-foreground shadow-sm"
      >
        {{ notice() }}
      </div>
    } @else if (showHint() && hint(); as h) {
      <div [class]="hintWrapClass()">
        <div
          class="ole-glass pointer-events-none flex items-center gap-2 rounded-full border border-border px-3 py-1 text-xs text-muted-foreground shadow-sm"
          data-sld-tool-hint
        >
          <span>{{ i18n.t(h.text) }}</span>
          @if (h.cancel) {
            <span class="text-muted-foreground/70">· {{ i18n.t(h.cancel) }}</span>
          }
        </div>
      </div>
    }
    @if (showBar()) {
      <div
        sldReportBarWidth="bar"
        role="toolbar"
        [class]="barClass()"
        (pointerenter)="barHover.set(true)"
        (pointerleave)="barHover.set(false)"
      >
        @if (unified() && ctx.feature('outline')) {
          <!-- Embedded outline toggle (the floating LeftPanel tab's role). -->
          <sld-toolbar-button
            [icon]="ListTree"
            [label]="i18n.t('outline.title')"
            [active]="outlineOpen()"
            [iconOnly]="true"
            [stacked]="true"
            (press)="toggleOutline()"
          />
        }
        @for (seg of segments(); track seg.kind + $index; let first = $first) {
          @if (!first && !unified()) {
            <div aria-hidden="true" class="mx-1 h-5 w-px bg-border"></div>
          }
          @switch (seg.kind) {
            @case ('tools') {
              @if (seg.kind === 'tools') {
                @for (def of seg.tools; track def.id) {
                  <sld-toolbar-button
                    [attr.data-tool]="def.id"
                    [icon]="def.icon"
                    [label]="i18n.t(def.labelKey)"
                    [hotkey]="def.hotkey"
                    [active]="active() === def.switchTo"
                    [iconOnly]="!unified() && (iconOnlyTool(def) || forceIconOnly())"
                    [stacked]="unified()"
                    [description]="toolTip(def)"
                    (press)="pick(def)"
                  />
                }
              }
            }
            @case ('draw') {
              <!-- The five free-drawing tools behind one button. The trigger
                   wears the ACTIVE drawing tool's icon; the label stays "Draw"
                   (a fixed width, so the centred bar never jumps). -->
              <sld-upward-popover [open]="menu() === 'draw'" (openChange)="setMenu('draw', $event)">
                <sld-toolbar-button
                  trigger
                  data-tool="draw"
                  [icon]="currentDraw()?.icon ?? drawGlyph"
                  [label]="i18n.t('tool.draw')"
                  [description]="i18n.t('tool.drawHint')"
                  [active]="!!currentDraw() || menu() === 'draw'"
                  [iconOnly]="false"
                  [hasMenu]="true"
                  [expanded]="menu() === 'draw'"
                  [suppressTooltip]="menu() === 'draw'"
                  [stacked]="unified()"
                  (press)="toggleMenu('draw')"
                />
                @for (def of drawTools(); track def.id) {
                  <button
                    type="button"
                    role="menuitem"
                    [attr.aria-current]="active() === def.switchTo ? 'true' : null"
                    [class]="itemClass(active() === def.switchTo)"
                    (click)="pickDrawing(def)"
                  >
                    <svg [sldIcon]="def.icon"></svg>
                    <span class="flex-1">{{ i18n.t(def.labelKey) }}</span>
                    <kbd class="ml-2 shrink-0 font-mono text-[10px] text-muted-foreground">{{ def.hotkey }}</kbd>
                  </button>
                }
              </sld-upward-popover>
            }
            @case ('undo') {
              <sld-toolbar-button
                data-tool="undo"
                [icon]="Undo2"
                [label]="i18n.t('tool.undo')"
                hotkey="⌘Z"
                [description]="i18n.t('tool.undoHint')"
                [iconOnly]="true"
                [disabled]="past() === 0"
                (press)="undo()"
              />
              <sld-toolbar-button
                data-tool="redo"
                [icon]="Redo2"
                [label]="i18n.t('tool.redo')"
                hotkey="⌘⇧Z"
                [description]="i18n.t('tool.redoHint')"
                [iconOnly]="true"
                [disabled]="future() === 0"
                (press)="redo()"
              />
            }
            @case ('layout') {
              <!-- Circuit diagrams have no auto-layout; their one drawing-wide
                   action is numbering the wires. -->
              @if (circuit()) {
                <sld-toolbar-button
                  data-tool="number-wires"
                  [icon]="Hash"
                  [label]="i18n.t('circuit.numberWires')"
                  [description]="i18n.t('circuit.numberWiresHint')"
                  [iconOnly]="forceIconOnly()"
                  [disabled]="!hasWires()"
                  (press)="numberWires()"
                />
              } @else {
                <sld-upward-popover [open]="menu() === 'layout'" (openChange)="setMenu('layout', $event)">
                  <sld-toolbar-button
                    trigger
                    data-tool="layout"
                    [icon]="Wand2"
                    [label]="i18n.t('layout.label')"
                    [description]="i18n.t('layout.hint')"
                    [active]="menu() === 'layout'"
                    [expanded]="menu() === 'layout'"
                    [iconOnly]="forceIconOnly()"
                    (press)="toggleMenu('layout')"
                  />
                  <ng-container *ngTemplateOutlet="layoutItems" />
                </sld-upward-popover>
              }
            }
          }
        }
        <!-- Host buttons (<sld-editor><… sldToolbarEnd>), after the editor's own tools. ngx-sldeditor addition. -->
        <ng-content />
        @if (unified()) {
          <!-- Phone-width substitute for [Undo, Redo, Layout] (+ clipboard). -->
          <sld-upward-popover [open]="menu() === 'more'" (openChange)="setMenu('more', $event)">
            <sld-toolbar-button
              trigger
              data-tool="more"
              [icon]="MoreHorizontal"
              [label]="i18n.t('tool.more')"
              [description]="i18n.t('tool.moreHint')"
              [active]="menu() === 'more'"
              [iconOnly]="true"
              [stacked]="true"
              (press)="toggleMenu('more')"
            />
            @if (ctx.feature('undoRedo')) {
              <button type="button" role="menuitem" [class]="itemClass(false, past() === 0)" [disabled]="past() === 0" (click)="run(undo)">
                <svg [sldIcon]="Undo2"></svg><span class="flex-1">{{ i18n.t('tool.undo') }}</span>
              </button>
              <button type="button" role="menuitem" [class]="itemClass(false, future() === 0)" [disabled]="future() === 0" (click)="run(redo)">
                <svg [sldIcon]="Redo2"></svg><span class="flex-1">{{ i18n.t('tool.redo') }}</span>
              </button>
              <div aria-hidden="true" class="my-1 h-px bg-border"></div>
            }
            <button type="button" role="menuitem" [class]="itemClass(false, !hasSelection())" [disabled]="!hasSelection()" (click)="run(cut)">
              <svg [sldIcon]="Scissors"></svg><span class="flex-1">{{ i18n.t('menu.cut') }}</span>
            </button>
            <button type="button" role="menuitem" [class]="itemClass(false, !hasSelection())" [disabled]="!hasSelection()" (click)="run(copy)">
              <svg [sldIcon]="Copy"></svg><span class="flex-1">{{ i18n.t('menu.copy') }}</span>
            </button>
            <button type="button" role="menuitem" [class]="itemClass(false, !hasClipboard())" [disabled]="!hasClipboard()" (click)="run(paste)">
              <svg [sldIcon]="Clipboard"></svg><span class="flex-1">{{ i18n.t('menu.paste') }}</span>
            </button>
            <div aria-hidden="true" class="my-1 h-px bg-border"></div>
            @if (circuit()) {
              <button type="button" role="menuitem" [class]="itemClass(false, !hasWires())" [disabled]="!hasWires()" (click)="run(numberWiresFn)">
                <svg [sldIcon]="Hash"></svg><span class="flex-1">{{ i18n.t('circuit.numberWires') }}</span>
              </button>
            } @else {
              <ng-container *ngTemplateOutlet="layoutItems" />
            }
          </sld-upward-popover>
          @if (ctx.feature('viewControls')) {
            <sld-view-menu-button [stacked]="true" />
          }
        }
      </div>
    }

    <ng-template #layoutItems>
      <button type="button" role="menuitem" [class]="itemClass(false, !layout().hasAnyElement || !layout().hasArrangedAny)"
        [disabled]="!layout().hasAnyElement || !layout().hasArrangedAny" (click)="run(autoArrangeAll)">
        <svg [sldIcon]="Wand2"></svg><span class="flex-1">{{ i18n.t('layout.allAuto') }}</span>
      </button>
      <button type="button" role="menuitem" [class]="itemClass(false, !layout().hasSelection || !layout().selectionHasArranged)"
        [disabled]="!layout().hasSelection || !layout().selectionHasArranged" (click)="run(autoArrangeSelection)">
        <svg [sldIcon]="Wand2"></svg><span class="flex-1">{{ i18n.t('layout.selAuto') }}</span>
      </button>
      @if (!unified()) {
        <div aria-hidden="true" class="my-1 h-px bg-border"></div>
      }
      <button type="button" role="menuitem" [class]="itemClass(false, !layout().hasGapsAll)"
        [disabled]="!layout().hasGapsAll" (click)="run(fillUnplacedAll)">
        <svg [sldIcon]="LayoutGrid"></svg><span class="flex-1">{{ i18n.t('layout.allFill') }}</span>
      </button>
      <button type="button" role="menuitem" [class]="itemClass(false, !layout().hasSelection || !layout().selectionHasGaps)"
        [disabled]="!layout().hasSelection || !layout().selectionHasGaps" (click)="run(fillUnplacedSelection)">
        <svg [sldIcon]="LayoutGrid"></svg><span class="flex-1">{{ i18n.t('layout.selFill') }}</span>
      </button>
    </ng-template>
  `,
})
export class SldFloatingToolbar {
  protected readonly ctx = inject(SldEditorContext);
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();

  protected readonly ChevronDown = ChevronDown;
  protected readonly Undo2 = Undo2;
  protected readonly Redo2 = Redo2;
  protected readonly Wand2 = Wand2;
  protected readonly LayoutGrid = LayoutGrid;
  protected readonly Hash = Hash;
  protected readonly ListTree = ListTree;
  protected readonly MoreHorizontal = MoreHorizontal;
  protected readonly Scissors = Scissors;
  protected readonly Copy = Copy;
  protected readonly Clipboard = Clipboard;
  protected readonly drawGlyph = DRAW_GLYPH;
  protected readonly itemClass = popoverItemClass;

  protected readonly active = select((s) => s.activeTool);
  private readonly placeKind = select((s) => s.placeKind);
  protected readonly circuit = select((s) => isCircuitDiagram(s.diagram));
  protected readonly past = select((s) => s.past.length);
  protected readonly future = select((s) => s.future.length);
  protected readonly hasSelection = select((s) => s.selection.length > 0);
  protected readonly hasClipboard = select((s) => s.clipboard != null);
  protected readonly hasWires = select((s) => (s.diagram.wires?.length ?? 0) > 0);
  // Subscribe at field-level so disabled state stays live while a menu is open.
  protected readonly layout = select((s) => layoutActions(s.diagram, s.selection), shallowEqual);
  protected readonly notice = fromStore(useNotice, (s) => s.text);
  protected readonly outlineOpen = fromStore(usePanels, (s) => s.outlineOpen);
  private readonly hintInput = select((s) => toolHintInput(s, isCircuitDiagram(s.diagram)), sameHintInput);
  protected readonly hint = computed(() => toolHint(this.hintInput()));

  /** Which upward menu is open (only one at a time). */
  protected readonly menu = signal<'draw' | 'layout' | 'more' | null>(null);
  /** While the pointer is over the toolbar, per-button tooltips appear in the
   *  same band as the hint bar and the two translucent panels collide. Fade
   *  the hint out on hover (its layout space is preserved via opacity so the
   *  bar doesn't jump) — you see the hint at rest, the tooltip on hover. */
  protected readonly barHover = signal(false);

  // How collapsed the bottom row is comes from measured widths (see
  // core/hooks/bottom-bar): labels go before this bar would touch the outline
  // tab or the view toolbar, in any language.
  protected readonly forceIconOnly = computed(() => barAtLeast(this.ctx.barMode(), 'tight'));
  protected readonly showHint = computed(
    () => this.ctx.feature('statusBar') && !barAtLeast(this.ctx.barMode(), 'dense'),
  );
  // Unified layout (`dense`, phones and very narrow editors): the outline tab
  // and the view toolbar disappear and their entry points are embedded
  // directly into this pill as a tab-bar-style row, so the whole bottom
  // chrome stays on a single visual row. Select and the annotation cluster's
  // labels are dropped — Pan is the default on touch and absorbs single-tap
  // selection (see PanTool).
  protected readonly unified = computed(() => barAtLeast(this.ctx.barMode(), 'dense'));
  protected readonly showBar = computed(() => this.ctx.feature('toolRail'));

  /** Centred in the editor when that clears both side pieces, otherwise slid
   *  towards the roomier side. */
  protected readonly center = computed(() => {
    const width = this.ctx.rowWidth();
    if (width == null || this.unified() || !this.showBar()) return null;
    return this.ctx.insets().left + barCenter(this.ctx.barWidths(), width);
  });

  protected readonly hostClass = computed(() =>
    cn(
      'pointer-events-none absolute z-20 flex w-max -translate-x-1/2 flex-col items-center gap-1.5',
      this.center() == null && 'left-1/2',
    ),
  );
  protected readonly hintWrapClass = computed(() =>
    cn('pointer-events-none transition-opacity duration-150', this.barHover() && 'opacity-0'),
  );
  protected readonly barClass = computed(() =>
    cn(
      'ole-glass pointer-events-auto flex flex-row items-center rounded-2xl border border-border shadow-sm',
        this.unified() ? 'max-w-full flex-wrap justify-center gap-0.5 p-1' : 'gap-0.5 p-1.5',
    ),
  );

  protected readonly drawTools = computed(() => {
    this.ctx.config();
    return DRAWING_TOOLS.filter((d) => this.ctx.toolEnabled(d.id));
  });
  protected readonly currentDraw = computed(() =>
    DRAWING_TOOLS.find((d) => d.switchTo === this.active()),
  );

  /** The bar's groups, as this drawing type, width and configuration show them. */
  protected readonly segments = computed<Segment[]>(() => {
    this.ctx.config();
    const circuit = this.circuit();
    const unified = this.unified();
    const out: Segment[] = [];
    let cur: ToolDef[] = [];
    for (const def of BAR_TOOLS) {
      if (unified && def.id === 'select') continue;
      if (this.ctx.toolEnabled(def.id)) cur.push(presentTool(def, circuit));
      if (def.groupBreakAfter) {
        if (cur.length) out.push({ kind: 'tools', tools: cur });
        cur = [];
      }
    }
    if (cur.length) out.push({ kind: 'tools', tools: cur });
    if (this.drawTools().length) out.push({ kind: 'draw' });
    if (!unified) {
      if (this.ctx.feature('undoRedo')) out.push({ kind: 'undo' });
      out.push({ kind: 'layout' });
    }
    return out;
  });

  protected iconOnlyTool(def: ToolDef): boolean {
    return ICON_ONLY.has(def.id);
  }

  protected toolTip(def: ToolDef): string {
    return def.id === 'place' && this.active() === 'place' && this.placeKind() == null
      ? this.i18n.t('tool.placeNoKindTooltip')
      : this.i18n.t(def.descriptionKey);
  }

  protected toggleMenu(k: 'draw' | 'layout' | 'more'): void {
    this.menu.update((cur) => (cur === k ? null : k));
  }

  protected setMenu(k: 'draw' | 'layout' | 'more', open: boolean): void {
    if (open) this.menu.set(k);
    else if (this.menu() === k) this.menu.set(null);
  }

  protected pick(def: ToolDef): void {
    this.store.getState().setActiveTool(def.switchTo, {
      placeKind: def.presetPlaceKind !== undefined ? def.presetPlaceKind : undefined,
    });
  }

  protected pickDrawing(def: ToolDef): void {
    this.menu.set(null);
    this.store.getState().setActiveTool(def.switchTo);
  }

  protected run(action: () => void): void {
    this.menu.set(null);
    action();
  }

  protected toggleOutline(): void {
    usePanels.getState().toggleOutline();
  }

  /** Number every potential (store `numberWires`) and say how many. */
  protected numberWires(): void {
    const n = this.store.getState().numberWires();
    useNotice
      .getState()
      .show(n > 0 ? this.i18n.t('circuit.numbered', { n }) : this.i18n.t('circuit.numberedNone'));
  }

  protected readonly numberWiresFn = () => this.numberWires();
  protected readonly undo = () => this.store.getState().undo();
  protected readonly redo = () => this.store.getState().redo();
  protected readonly cut = () => this.store.getState().cutSelection();
  protected readonly copy = () => this.store.getState().copySelection();
  protected readonly paste = () => this.store.getState().pasteClipboard();
  protected readonly autoArrangeAll = () => this.store.getState().autoArrangeAll();
  protected readonly autoArrangeSelection = () => this.store.getState().autoArrangeSelection();
  protected readonly fillUnplacedAll = () => this.store.getState().fillUnplacedAll();
  protected readonly fillUnplacedSelection = () => this.store.getState().fillUnplacedSelection();
}
