/**
 * `<sld-contextual-toolbar>` — Canva-style floating toolbar that follows the
 * selected element (or selection bbox) and the selected wire/node. Port of
 * the React original's `components/ContextualToolbar.tsx`: the relevant
 * primary actions (rotate / mirror / colour / delete for elements, reset path
 * for a hand-routed wire, delete for nodes) right next to the work, so the eye
 * doesn't need to travel.
 *
 * Position is updated each frame via rAF + DOM transform — no signal writes in
 * the hot loop. The toolbar reads from the canvas DOM each frame which means
 * it tracks pan, zoom, and element/wire moves "for free".
 */

import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  computed,
  effect,
  inject,
} from '@angular/core';
import { FlipHorizontal, RotateCw, Spline, Trash2 } from 'lucide';
import type { LocaleKey } from '../../core/i18n';
import { COLOR_ORDER, inkClass } from '../../core/lib/colors';
import type { DiagramColor } from '../../core/model';
import { SldI18n } from '../i18n/i18n.service';
import { buttonVariants } from '../shared/cn';
import { SldIconDirective } from '../shared/icon.component';
import { SldTooltip } from '../shared/tooltip';
import { injectEditorStore, select } from '../store/store-signal';

/** Swatch labels, spelled out rather than built by template so the keys stay
 *  greppable and type-checked against the message table. */
const COLOR_LABEL: Record<DiagramColor, LocaleKey> = {
  default: 'ctx.colorDefault',
  red: 'ctx.colorRed',
  amber: 'ctx.colorAmber',
  green: 'ctx.colorGreen',
  blue: 'ctx.colorBlue',
  gray: 'ctx.colorGray',
  brown: 'ctx.colorBrown',
  'green-yellow': 'ctx.colorGreenYellow',
};

const GAP_PX = 12;
const TOP_FLIP_THRESHOLD_PX = 56;

@Component({
  selector: 'sld-contextual-toolbar',
  imports: [SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class:
      'ole-glass pointer-events-auto fixed left-0 top-0 z-30 hidden items-center gap-0.5 rounded-2xl border border-border p-1 shadow-md',
    role: 'toolbar',
    '[attr.aria-label]': 'ariaLabel()',
  },
  template: `
    @if (isWireMode() && wireIsManual()) {
      <ng-template #resetTip>
        <div class="space-y-0.5">
          <div>
            <span class="font-medium">{{ i18n.t('ctx.resetWirePath') }}</span>
          </div>
          <div class="text-muted-foreground">{{ i18n.t('ctx.resetWirePathHint') }}</div>
        </div>
      </ng-template>
      <button
        type="button"
        [class]="iconBtn"
        [sldTooltip]="resetTip"
        (click)="resetWirePath()"
        [attr.aria-label]="i18n.t('ctx.resetWirePath')"
      >
        <svg [sldIcon]="Spline"></svg>
      </button>
      <div aria-hidden="true" class="mx-0.5 h-4 w-px bg-border"></div>
    }
    @if (!hideTransform()) {
      <ng-template #rotateTip>
        <div class="space-y-0.5">
          <div>
            <span class="font-medium">{{ i18n.t('ctx.rotate') }}</span>
            <span class="ml-1.5 text-muted-foreground">R</span>
          </div>
          <div class="text-muted-foreground">{{ i18n.t('ctx.rotateHint') }}</div>
        </div>
      </ng-template>
      <button
        type="button"
        [class]="iconBtn"
        [sldTooltip]="rotateTip"
        (click)="rotate()"
        [attr.aria-label]="i18n.t('ctx.rotate')"
      >
        <svg [sldIcon]="RotateCw"></svg>
      </button>
      <ng-template #mirrorTip>
        <div class="space-y-0.5">
          <div>
            <span class="font-medium">{{ i18n.t('ctx.mirror') }}</span>
            <span class="ml-1.5 text-muted-foreground">M</span>
          </div>
          <div class="text-muted-foreground">{{ i18n.t('ctx.mirrorHint') }}</div>
        </div>
      </ng-template>
      <button
        type="button"
        [class]="iconBtn"
        [sldTooltip]="mirrorTip"
        (click)="mirror()"
        [attr.aria-label]="i18n.t('ctx.mirrorTitle')"
      >
        <svg [sldIcon]="FlipHorizontal"></svg>
      </button>
      <div aria-hidden="true" class="mx-0.5 h-4 w-px bg-border"></div>
    }
    @if (canColor()) {
      <div role="group" [attr.aria-label]="i18n.t('ctx.color')" class="flex items-center gap-0.5">
        @for (c of colors; track c) {
          <button
            type="button"
            (click)="setColor(c)"
            [sldTooltip]="i18n.t(colorLabel[c])"
            [attr.aria-label]="i18n.t(colorLabel[c])"
            class="ole-swatch flex size-7 items-center justify-center rounded-md transition-colors hover:bg-accent"
          >
            <!-- The dot must show what the canvas will actually do, and the
                 canvas themes by a .dark CLASS, not color-scheme — so it wears
                 the same ole-ink-* class the renderer uses and paints from
                 currentColor. Hard-coding either hex here would silently
                 disagree in one of the two themes; default has no class and
                 inherits theme ink, which is exactly what an uncoloured
                 object does. -->
            <span
              aria-hidden="true"
              [class]="'size-3.5 rounded-full border border-border bg-current ' + ink(c)"
            ></span>
          </button>
        }
      </div>
      <div aria-hidden="true" class="mx-0.5 h-4 w-px bg-border"></div>
    }
    <ng-template #deleteTip>
      <div class="space-y-0.5">
        <div>
          <span class="font-medium">{{ i18n.t('ctx.delete') }}</span>
          <span class="ml-1.5 text-muted-foreground">Del</span>
        </div>
        <div class="text-muted-foreground">{{ deleteHint() }}</div>
      </div>
    </ng-template>
    <button
      type="button"
      [class]="deleteBtn"
      [sldTooltip]="deleteTip"
      (click)="remove()"
      [attr.aria-label]="i18n.t('ctx.delete')"
    >
      <svg [sldIcon]="Trash2"></svg>
    </button>
  `,
})
export class SldContextualToolbar {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  private readonly el = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;

  protected readonly Spline = Spline;
  protected readonly RotateCw = RotateCw;
  protected readonly FlipHorizontal = FlipHorizontal;
  protected readonly Trash2 = Trash2;
  protected readonly colors = COLOR_ORDER;
  protected readonly colorLabel = COLOR_LABEL;

  private readonly selection = select((s) => s.selection);
  private readonly selectedNode = select((s) => s.selectedNode);
  private readonly selectedWire = select((s) => s.selectedWire);
  private readonly activeTool = select((s) => s.activeTool);
  private readonly selectedAnnotations = select((s) => s.selectedAnnotations);
  private readonly wireRenders = select((s) => s.internal.wireRenders);
  protected readonly wireIsManual = computed(() => {
    const w = this.selectedWire();
    return w != null && this.wireRenders().get(w)?.userEdited === true;
  });

  protected readonly isWireMode = computed(
    () => this.selection().length === 0 && this.selectedWire() != null,
  );
  protected readonly isNodeMode = computed(
    () => this.selection().length === 0 && !this.isWireMode() && this.selectedNode() != null,
  );
  protected readonly hideTransform = computed(() => this.isNodeMode() || this.isWireMode());
  // Junctions carry no `color`, so a node selection has nothing to paint;
  // everything else (elements, buses, the selected wire, annotations) does.
  protected readonly canColor = computed(
    () =>
      !this.isNodeMode() &&
      (this.selection().length > 0 ||
        this.selectedWire() != null ||
        this.selectedAnnotations().length > 0),
  );
  protected readonly ariaLabel = computed(() =>
    this.isWireMode()
      ? this.i18n.t('ctx.ariaWire')
      : this.isNodeMode()
        ? this.i18n.t('ctx.ariaNode')
        : this.i18n.t('ctx.ariaElement'),
  );
  protected readonly deleteHint = computed(() =>
    this.isWireMode()
      ? this.i18n.t('ctx.deleteHintWire')
      : this.isNodeMode()
        ? this.i18n.t('ctx.deleteHintNode')
        : this.i18n.t('ctx.deleteHintElement'),
  );

  /** `<Button variant="ghost" size="icon" className="size-7">` (size-7 replaces h-9 w-9). */
  protected readonly iconBtn = buttonVariants('ghost', 'icon', 'size-7', ['h-9', 'w-9']);
  /** Delete: `className="size-7 text-destructive hover:text-destructive"`. */
  protected readonly deleteBtn = buttonVariants(
    'ghost',
    'icon',
    'size-7 text-destructive hover:text-destructive',
    ['h-9', 'w-9', 'hover:text-accent-foreground'],
  );

  constructor() {
    effect((onCleanup) => {
      const el = this.el;
      const selection = this.selection();
      const selectedNode = this.selectedNode();
      const selectedWire = this.selectedWire();
      const activeTool = this.activeTool();

      const isElementMode = selection.length > 0;
      const isWireMode = !isElementMode && selectedWire != null;
      const isNodeMode = !isElementMode && !isWireMode && selectedNode != null;
      const visible =
        (isElementMode || isWireMode || isNodeMode) &&
        (activeTool === 'select' || activeTool === 'pan');
      if (!visible) {
        el.style.display = 'none';
        return;
      }
      el.style.display = 'flex';
      const scope: ParentNode = el.closest('.ole-root') ?? document;

      let raf = 0;
      let lastTransform = '';
      const tick = () => {
        let left = Infinity;
        let right = -Infinity;
        let top = Infinity;
        let bottom = -Infinity;
        let any = false;
        const accept = (r: DOMRect) => {
          if (r.width === 0 && r.height === 0) return;
          if (r.left < left) left = r.left;
          if (r.right > right) right = r.right;
          if (r.top < top) top = r.top;
          if (r.bottom > bottom) bottom = r.bottom;
          any = true;
        };
        if (isElementMode) {
          for (const id of selection) {
            const node = scope.querySelector(`[data-element-id="${CSS.escape(id)}"]`);
            if (node) accept(node.getBoundingClientRect());
          }
        } else if (isWireMode && selectedWire) {
          const w = scope.querySelector(
            `polyline.ole-wire[data-wire-id="${CSS.escape(selectedWire)}"]`,
          );
          if (w) accept(w.getBoundingClientRect());
        } else if (isNodeMode && selectedNode) {
          const wires = scope.querySelectorAll(
            `polyline.ole-wire[data-node-id="${CSS.escape(selectedNode)}"]`,
          );
          for (const w of wires) accept(w.getBoundingClientRect());
        }
        if (any) {
          const cx = (left + right) / 2;
          let ty = top - GAP_PX;
          let translateY = '-100%';
          // Flip below if there's no room above.
          if (ty < TOP_FLIP_THRESHOLD_PX) {
            ty = bottom + GAP_PX;
            translateY = '0%';
          }
          const transform = `translate3d(${cx}px, ${ty}px, 0) translate(-50%, ${translateY})`;
          if (transform !== lastTransform) {
            el.style.transform = transform;
            lastTransform = transform;
          }
        }
        raf = requestAnimationFrame(tick);
      };
      raf = requestAnimationFrame(tick);
      onCleanup(() => cancelAnimationFrame(raf));
    });
  }

  protected ink(c: DiagramColor): string {
    return inkClass(c) ?? '';
  }

  protected resetWirePath(): void {
    const w = this.selectedWire();
    if (w) this.store.getState().resetWirePath(w);
  }

  protected rotate(): void {
    this.store.getState().rotateSelection(90);
  }

  protected mirror(): void {
    this.store.getState().mirrorSelection();
  }

  protected setColor(c: DiagramColor): void {
    this.store.getState().setSelectionColor(c);
  }

  protected remove(): void {
    const s = this.store.getState();
    if (this.isWireMode()) s.deleteSelectedWire();
    else if (this.isNodeMode()) s.deleteSelectedNode();
    else s.deleteSelection();
  }
}
