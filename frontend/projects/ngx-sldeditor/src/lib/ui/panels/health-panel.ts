/**
 * Port of the React original's `components/HealthPanel.tsx`.
 *
 * The checks panel: every health issue in one list, the load totals, and the
 * "this is intentional" escape hatch. Opened from the view toolbar (badge =
 * open problems) or by clicking a marker on the canvas.
 *
 *   - `<sld-health-menu-btn>`  the view toolbar's button + first-run intro +
 *                              the persistent upward popover (HealthMenuBtn /
 *                              HealthMenuPopover)
 *   - `<sld-health-controls>`  the panel body (HealthControls), also inlined
 *                              in the dense view menu
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  afterRenderEffect,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { Stethoscope, X } from 'lucide';
import type { InternalModel } from '../../core/compiler/internal-model';
import { centerOnWorld } from '../../core/canvas/fit-to-content';
import type { HealthIssue, LoadSummary } from '../../core/health';
import { centerPoint, issueText, targetName } from '../../core/health/present';
import { healthFor, openProblems } from '../../core/health/use-health';
import { useHostActions } from '../../core/hooks/use-host-actions';
import { useOnboarding } from '../../core/hooks/use-onboarding';
import { usePanels } from '../../core/hooks/use-panels';
import type { LocaleKey } from '../../core/i18n';
import { SldI18n } from '../i18n/i18n.service';
import { buttonVariants, cn } from '../shared/cn';
import { SldIconDirective } from '../shared/icon.component';
import { SldTooltip } from '../shared/tooltip';
import { SldUpwardPopover } from '../shared/upward-popover';
import { fromStore, injectEditorStore, select } from '../store/store-signal';

/** Set once the user has acknowledged the first-run explanation (Got it /
 *  Show / opening the panel): until then it may come back on a later visit. */
const INTRO_KEY = 'ole-health-intro-seen';
/** How long the drawing must sit unchanged before the explanation appears:
 *  the 10-25 walkthrough saw it pop up mid-wire, about a breaker that was
 *  unwired only because the user had not finished drawing yet. */
const INTRO_IDLE_MS = 4000;

function introSeen(): boolean {
  try {
    return window.localStorage.getItem(INTRO_KEY) === '1';
  } catch {
    return true; // no storage: never nag
  }
}
function markIntroSeen(): void {
  try {
    window.localStorage.setItem(INTRO_KEY, '1');
  } catch {
    // ignore
  }
}

/** Width of the checks panel (w-80) plus the gap kept from the properties. */
const PANEL_W = 320;
const GAP = 8;

// ---------------------------------------------------------------- controls

interface IssueVm {
  issue: HealthIssue;
  text: string;
  /** Connect target for a `looks-joined` wire end (one-click fix). */
  joins: string | null;
}

interface GroupVm {
  code: string;
  label: string;
  dot: string;
  items: IssueVm[];
  open: boolean;
}

interface LoadVm {
  id: string;
  name: string;
  loading: string | null;
  loadingCls: string;
  figures: string;
  parallel: string | null;
}

/** "380 kW · 422 kVA · 609 A": current only where the voltage is known. */
function loadFigures(internal: InternalModel, l: LoadSummary): string {
  const parts = [`${Math.round(l.knownKW)} kW`, `${Math.round(l.knownKVA)} kVA`];
  const un = busVoltage(internal, l.targetId);
  if (un) parts.push(`${Math.round(l.knownKVA / (Math.sqrt(3) * un))} A`);
  return parts.join(' · ');
}

/** Line voltage (kV) at a bus or busbar element, when it says. */
function busVoltage(internal: InternalModel, id: string): number | undefined {
  const params = internal.buses.get(id)?.bus.params ?? internal.elements.get(id)?.element.params;
  const un = params?.['Un'];
  return typeof un === 'number' && un > 0 ? un : undefined;
}

function severityDot(sev: HealthIssue['severity']): string {
  return sev === 'error' ? 'bg-red-600' : sev === 'warning' ? 'bg-amber-500' : 'bg-muted-foreground/50';
}

@Component({
  selector: 'sld-health-controls',
  imports: [NgTemplateOutlet, SldIconDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { style: 'display: contents' },
  template: `
    <div data-ole-occludes="" class="flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-1 text-xs">
      <div class="flex items-center justify-between gap-2 ps-2 pb-1">
        <span class="text-[12px] font-medium">{{ i18n.t('health.title') }}</span>
        <span class="flex items-center gap-1">
          <label class="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted-foreground">
            <input type="checkbox" [checked]="markers()" (change)="setMarkers($any($event.target).checked)" />
            {{ i18n.t('health.markers') }}
          </label>
          @if (closable()) {
            <button
              type="button"
              [attr.aria-label]="i18n.t('common.close')"
              class="rounded-md p-1 text-muted-foreground hover:bg-accent hover:text-foreground"
              (click)="closed.emit()"
            >
              <svg [sldIcon]="X" class="size-3.5"></svg>
            </button>
          }
        </span>
      </div>
      <div #list class="flex max-h-[55vh] flex-col gap-1 overflow-y-auto">
        @if (problems().length === 0) {
          <div class="px-2 py-1.5 text-[11px] text-muted-foreground">{{ i18n.t('health.none') }}</div>
        } @else {
          <div class="px-2 pt-1 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            {{ i18n.t('health.sectionProblems') }} · {{ problems().length }}
          </div>
          <ng-container *ngTemplateOutlet="groupsTpl; context: { $implicit: problemGroups(), action: 'dismiss' }" />
        }
        @if (loads().length > 0) {
          <div class="px-2 pt-2 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            {{ i18n.t('health.sectionLoads') }}
          </div>
          @for (l of loads(); track l.id) {
            <button
              type="button"
              class="flex flex-col gap-0.5 rounded-md px-2 py-1 text-left text-[11px] hover:bg-accent"
              (click)="locate(l.id)"
            >
              <span class="flex items-baseline justify-between gap-2">
                <span class="min-w-0 truncate font-medium">{{ l.name }}</span>
                @if (l.loading) {
                  <span [class]="l.loadingCls">{{ l.loading }}</span>
                }
              </span>
              <span class="tabular-nums text-muted-foreground">{{ l.figures }}</span>
              @if (l.parallel) {
                <span class="text-muted-foreground">{{ l.parallel }}</span>
              }
            </button>
          }
        }
        @if (noteGroups().count > 0) {
          <details class="px-0">
            <summary class="cursor-pointer px-2 pt-2 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
              {{ i18n.t('health.sectionNotes') }} · {{ noteGroups().count }}
            </summary>
            <ng-container *ngTemplateOutlet="groupsTpl; context: { $implicit: noteGroups().groups, action: 'dismiss' }" />
          </details>
        }
        @if (dismissedGroups().count > 0) {
          <details>
            <summary class="cursor-pointer px-2 pt-2 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
              {{ i18n.t('health.sectionDismissed') }} · {{ dismissedGroups().count }}
            </summary>
            <ng-container *ngTemplateOutlet="groupsTpl; context: { $implicit: dismissedGroups().groups, action: 'restore' }" />
          </details>
        }
      </div>
      <div class="border-t border-border/60 px-2 pt-1.5 text-[10px] leading-snug text-muted-foreground">
        {{ i18n.t('health.disclaimer') }}
      </div>
    </div>

    <!--
      One row per issue, but issues of the same kind fold under one header
      ("Not connected ×20") once there are two or more: a drawing whose wires
      all stop short of their terminals would otherwise bury everything else.
      The group holding the focused issue (a marker click) opens itself.
    -->
    <ng-template #groupsTpl let-groups let-action="action">
      @for (g of asGroups(groups); track g.code) {
        @if (g.items.length === 1) {
          <ng-container *ngTemplateOutlet="rowTpl; context: { $implicit: g.items[0], action: action }" />
        } @else {
          <details [attr.open]="g.open ? '' : null">
            <summary class="flex cursor-pointer list-none items-center gap-2 rounded-md px-2 py-1.5 hover:bg-accent">
              <span aria-hidden="true" [class]="'size-2 shrink-0 rounded-full ' + g.dot"></span>
              <span class="min-w-0 flex-1 text-[11px] font-medium text-foreground">{{ g.label }}</span>
              <span class="shrink-0 text-[11px] tabular-nums text-muted-foreground">×{{ g.items.length }}</span>
            </summary>
            <div class="ms-3 border-s border-border/60 ps-1">
              @for (vm of g.items; track vm.issue.id) {
                <ng-container *ngTemplateOutlet="rowTpl; context: { $implicit: vm, action: action }" />
              }
            </div>
          </details>
        }
      }
    </ng-template>

    <ng-template #rowTpl let-row let-action="action">
      @let vm = asIssue(row);
      <div
        [attr.data-issue]="vm.issue.id"
        [class]="rowCls(vm.issue.id)"
      >
        <span aria-hidden="true" [class]="'mt-1 size-2 shrink-0 rounded-full ' + dot(vm.issue.severity)"></span>
        <button
          type="button"
          class="min-w-0 flex-1 text-left text-[11px] leading-snug text-foreground"
          (click)="go(vm.issue)"
        >
          {{ vm.text }}
        </button>
        @if (action === 'dismiss' && vm.joins) {
          <button
            type="button"
            class="shrink-0 rounded bg-primary px-1.5 py-0.5 text-[10px] text-primary-foreground hover:opacity-90"
            (click)="connect(vm.issue, vm.joins)"
          >
            {{ i18n.t('health.connect') }}
          </button>
        }
        @if (action) {
          <button
            type="button"
            class="shrink-0 rounded px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-background hover:text-foreground"
            (click)="setDismissed(vm.issue, action === 'dismiss')"
          >
            {{ action === 'dismiss' ? i18n.t('health.dismiss') : i18n.t('health.restore') }}
          </button>
        }
      </div>
    </ng-template>
  `,
})
export class SldHealthControls {
  /** Show the close button (the original's `onClose` prop was passed). */
  readonly closable = input<boolean>(false);
  readonly closed = output<void>();

  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  private readonly host = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;
  protected readonly X = X;
  protected readonly dot = severityDot;

  private readonly diagram = select((s) => s.diagram);
  private readonly internal = select((s) => s.internal);
  protected readonly markers = fromStore(usePanels, (s) => s.healthMarkers);
  protected readonly focus = fromStore(usePanels, (s) => s.healthFocus);

  private readonly report = computed(() => healthFor(this.diagram(), this.internal()));
  private readonly t = (key: LocaleKey, params?: Record<string, string | number>) =>
    this.i18n.t(key, params);

  protected readonly problems = computed(() => openProblems(this.report()));
  protected readonly problemGroups = computed(() => this.group(this.problems()));
  protected readonly noteGroups = computed(() => {
    const notes = this.report().issues.filter((i) => i.severity === 'info' && !i.dismissed);
    return { count: notes.length, groups: this.group(notes) };
  });
  protected readonly dismissedGroups = computed(() => {
    const dismissed = this.report().issues.filter((i) => i.dismissed);
    return { count: dismissed.length, groups: this.group(dismissed) };
  });

  protected readonly loads = computed<LoadVm[]>(() => {
    const internal = this.internal();
    // Load totals are a single-line notion (kW per bus / transformer); a
    // circuit diagram's coils and lamps are not "loads" in that sense.
    if (internal.diagramType === 'circuit') return [];
    const t = this.t;
    return this.report().loads.map((l) => ({
      id: l.targetId,
      name: targetName(internal, l.targetId, t),
      loading:
        l.known > 0 && l.loadingPct !== undefined
          ? t('health.loading', { pct: Math.round(l.loadingPct), rating: Math.round(l.ratingKVA ?? 0) })
          : null,
      loadingCls: cn(
        'shrink-0 tabular-nums',
        (l.loadingPct ?? 0) > 100 ? 'text-amber-600' : 'text-muted-foreground',
      ),
      figures:
        l.known === 0
          ? t('health.loadNone', { t: l.total })
          : `${loadFigures(internal, l)} · ${
              l.known === l.total
                ? t('health.loadAll', { t: l.total })
                : t('health.loadKnown', { k: l.known, t: l.total })
            }`,
      parallel:
        l.parallelWith && l.parallelWith.length > 0
          ? t('health.parallel', { names: l.parallelWith.map((id) => targetName(internal, id, t)).join(', ') })
          : null,
    }));
  });

  constructor() {
    // A marker click focuses an issue: bring it into view.
    afterRenderEffect(() => {
      const focus = this.focus();
      this.problemGroups();
      if (!focus) return;
      this.host.parentElement
        ?.querySelector(`[data-issue="${CSS.escape(focus)}"]`)
        ?.scrollIntoView({ block: 'nearest' });
    });
  }

  private group(list: HealthIssue[]): GroupVm[] {
    const internal = this.internal();
    const focus = this.focus();
    const byCode = new Map<string, HealthIssue[]>();
    for (const i of list) byCode.set(i.code, [...(byCode.get(i.code) ?? []), i]);
    return [...byCode].map(([code, items]) => ({
      code,
      label: this.t(`health.label.${code}` as LocaleKey),
      dot: severityDot(items[0].severity),
      open: items.some((i) => i.id === focus),
      items: items.map((issue) => ({
        issue,
        text: issueText(this.t, internal, issue),
        joins:
          issue.code === 'looks-joined' && typeof issue.data?.['joins'] === 'string'
            ? (issue.data['joins'] as string)
            : null,
      })),
    }));
  }

  protected rowCls(id: string): string {
    return cn(
      'group flex items-start gap-2 rounded-md px-2 py-1.5 hover:bg-accent',
      this.focus() === id && 'bg-accent',
    );
  }

  /** Template-context casts (ngTemplateOutlet contexts are untyped). */
  protected asGroups(g: unknown): GroupVm[] {
    return g as GroupVm[];
  }
  protected asIssue(r: unknown): IssueVm {
    return r as IssueVm;
  }

  protected setMarkers(on: boolean): void {
    usePanels.getState().setHealthMarkers(on);
  }

  protected go(issue: HealthIssue): void {
    const target = issue.targets[0];
    if (!target) return;
    const st = this.store.getState();
    if (st.internal.elements.has(target) || st.internal.buses.has(target) || st.internal.junctions.has(target)) {
      st.setSelection([target]);
    }
    usePanels.getState().setHealthOpen(true, issue.id);
    const at = centerPoint(st.internal, target);
    if (at) centerOnWorld(at);
    useHostActions.getState().onHealthEvent?.({ type: 'open', issueId: issue.id, code: issue.code });
  }

  protected locate(id: string): void {
    const st = this.store.getState();
    if (st.internal.elements.has(id) || st.internal.buses.has(id)) st.setSelection([id]);
    const at = centerPoint(st.internal, id);
    if (at) centerOnWorld(at);
  }

  /** Join a wire end to the point it visibly sits on: one undo step. */
  protected connect(issue: HealthIssue, target: string): void {
    this.store.getState().mergeJunctionInto(issue.targets[0], target);
    useHostActions.getState().onHealthEvent?.({ type: 'fix', issueId: issue.id, code: issue.code });
  }

  protected setDismissed(issue: HealthIssue, d: boolean): void {
    this.store.getState().setHealthDismissed(issue.id, d);
    useHostActions.getState().onHealthEvent?.({
      type: d ? 'dismiss' : 'restore',
      issueId: issue.id,
      code: issue.code,
    });
  }
}

// ------------------------------------------------------------ menu button

@Component({
  selector: 'sld-health-menu-btn',
  imports: [SldIconDirective, SldTooltip, SldUpwardPopover, SldHealthControls],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'relative block' },
  template: `
    @if (intro() && !open()) {
      <div
        role="status"
        class="ole-glass ole-health-intro ole-health-panel absolute bottom-full end-0 mb-2 w-64 rounded-xl border border-border p-3 text-xs shadow-md"
      >
        <div class="text-[12px] font-medium">{{ i18n.t('health.title') }}</div>
        <p class="mt-1 leading-snug text-muted-foreground">{{ i18n.t('health.intro', { n: count() }) }}</p>
        <div class="mt-2 flex justify-end gap-1.5">
          <button
            type="button"
            class="rounded-md px-2 py-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
            (click)="ack(false)"
          >
            {{ i18n.t('health.introOk') }}
          </button>
          <button
            type="button"
            class="rounded-md bg-primary px-2 py-1 text-[11px] text-primary-foreground hover:opacity-90"
            (click)="ack(true)"
          >
            {{ i18n.t('health.introShow') }}
          </button>
        </div>
      </div>
    }
    <!-- Stays open while the user fixes what it lists: clicking the canvas or
         a property field used to close it (10-25 walkthrough). -->
    <sld-upward-popover
      [open]="open()"
      (openChange)="setOpen($event)"
      [persistent]="true"
      panelClass="ole-health-panel"
      [panelStyle]="shift() ? 'right: ' + shift() + 'px' : null"
    >
      <button
        trigger
        type="button"
        [class]="btnCls"
        [attr.aria-label]="i18n.t('health.title')"
        [attr.aria-expanded]="open()"
        [sldTooltip]="tip"
        (click)="setOpen(!open())"
      >
        <svg [sldIcon]="Stethoscope"></svg>
        @if (count() > 0) {
          <span
            class="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-amber-500 px-1 text-[9px] font-semibold leading-none text-white"
          >
            {{ count() > 99 ? '99+' : count() }}
          </span>
        }
      </button>
      <sld-health-controls [closable]="true" (closed)="setOpen(false)" />
    </sld-upward-popover>
    <ng-template #tip>
      <div class="space-y-0.5">
        <div class="font-medium">{{ i18n.t('health.title') }}</div>
        <div class="text-muted-foreground">
          {{ i18n.t(circuit() ? 'health.hintCircuit' : 'health.hint') }}
        </div>
      </div>
    </ng-template>
  `,
})
export class SldHealthMenuBtn {
  protected readonly i18n = inject(SldI18n);
  private readonly host = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;
  protected readonly Stethoscope = Stethoscope;
  protected readonly btnCls = buttonVariants('ghost', 'icon', 'ole-health-btn relative');

  private readonly diagram = select((s) => s.diagram);
  private readonly internal = select((s) => s.internal);
  // A circuit diagram adds up no loads, so its hint must not promise to.
  protected readonly circuit = computed(() => this.internal().diagramType === 'circuit');
  protected readonly count = computed(
    () => openProblems(healthFor(this.diagram(), this.internal())).length,
  );
  protected readonly open = fromStore(usePanels, (s) => s.healthOpen);
  private readonly onboarding = fromStore(useOnboarding, (s) => !s.dismissed);
  protected readonly intro = signal(false);
  protected readonly shift = signal(0);

  private readonly selection = select((s) => s.selection);
  private readonly selectedAnnotations = select((s) => s.selectedAnnotations);
  private readonly selectedWire = select((s) => s.selectedWire);

  constructor() {
    // The first time a drawing shows problems, explain once what the dots
    // are — after the user pauses, never while the quick-start card is up, and
    // only when the button is actually on screen (a host may hide it, e.g. in
    // a marketing demo). Every edit restarts the wait.
    effect((onCleanup) => {
      const internal = this.internal();
      const count = this.count();
      // Something worth checking: a wire, or a handful of symbols. A lone
      // symbol just dropped on the canvas is "unwired" only because drawing
      // has begun.
      const drawn = internal.wireRenders.size > 0 || internal.elements.size >= 4;
      if (this.intro() || this.open() || this.onboarding() || count === 0 || !drawn || introSeen()) return;
      const timer = setTimeout(() => {
        const btn = this.host.querySelector<HTMLElement>('.ole-health-btn');
        if (btn && btn.offsetParent !== null) this.intro.set(true);
      }, INTRO_IDLE_MS);
      onCleanup(() => clearTimeout(timer));
    });
    // Problems all fixed before the user read it: nothing left to explain.
    effect(() => {
      if (this.intro() && this.count() === 0) this.intro.set(false);
    });

    // The panel stays open while the user edits, and the properties panel
    // (selection) sits right above it on the same edge: slide left of it
    // rather than cover the fields the user is about to type in. Where there
    // is no room (narrow windows) it stays put.
    const measure = () => {
      const anchor = this.host.getBoundingClientRect();
      const props = document.querySelector('.ole-right-panel')?.getBoundingClientRect();
      if (!props || props.width === 0) return this.shift.set(0);
      const need = anchor.right - (props.left - GAP);
      this.shift.set(need > 0 && props.left - GAP - PANEL_W > GAP ? need : 0);
    };
    afterRenderEffect((onCleanup) => {
      if (!this.open()) return;
      this.selection();
      this.selectedAnnotations();
      this.selectedWire();
      measure();
      window.addEventListener('resize', measure);
      onCleanup(() => window.removeEventListener('resize', measure));
    });
    inject(DestroyRef).onDestroy(() => window.removeEventListener('resize', measure));
  }

  protected ack(show: boolean): void {
    markIntroSeen();
    this.intro.set(false);
    if (show) usePanels.getState().setHealthOpen(true);
  }

  protected setOpen(v: boolean): void {
    if (v && this.intro()) this.ack(false);
    usePanels.getState().setHealthOpen(v);
  }
}
