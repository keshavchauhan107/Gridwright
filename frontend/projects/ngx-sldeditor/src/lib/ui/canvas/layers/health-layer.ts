/**
 * Port of the React original's `canvas/HealthLayer.tsx`.
 *
 * Health-check markers and load figures on the canvas.
 *
 * A small dot at the top-right of every device, bus or junction a warning is
 * about (red for an error, amber for a warning). Notes get a quiet hollow dot
 * only while the checks panel is open, so the drawing is not peppered with
 * dots for things that are probably fine; the issue picked in the panel gets
 * a ring.
 * Transformers, UPSs and buses with load behind them get a short figure
 * ("320 kW · 64%"). Canvas only: none of this reaches an export.
 */

import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { usePanels } from '../../../core/hooks/use-panels';
import { useHostActions } from '../../../core/hooks/use-host-actions';
import { healthFor } from '../../../core/health/use-health';
import { issueText, markerPoint, targetBox } from '../../../core/health/present';
import type { HealthIssue } from '../../../core/health';
import { fromStore, injectEditorStore, select } from '../../store/store-signal';
import { SldI18n } from '../../i18n/i18n.service';

/** Bound the marker count on pathological drawings (hundreds of broken
 *  joints): the panel still lists everything. */
const MAX_MARKERS = 300;
/** Rough advance of one character of the 9px figure, and the width of a
 *  device's name/params block beside it, in canvas units: enough to tell
 *  whether a figure would land on a neighbour. */
const FIGURE_CHAR_W = 5.2;
const LABEL_W = 45;

interface MarkerVm {
  key: string;
  at: [number, number];
  severity: string;
  issueId: string;
  code: string;
  target: string;
  title: string;
}

interface FigureVm {
  key: string;
  at: [number, number];
  anchor: 'start' | 'end';
  text: string;
  over: boolean;
}

interface RingVm {
  key: string;
  x: number;
  y: number;
  w: number;
  h: number;
}

interface HealthVm {
  markers: MarkerVm[];
  figures: FigureVm[];
  rings: RingVm[];
}

@Component({
  selector: 'g[sld-health-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-health-layer', 'pointer-events': 'none' },
  template: `
    @if (vm(); as v) {
      <!-- Keyed on the focused issue too, so the pulse replays when the panel
           picks another issue on the same target. -->
      @for (r of v.rings; track r.key) {
        <svg:rect
          class="ole-health-focus"
          [attr.x]="r.x"
          [attr.y]="r.y"
          [attr.width]="r.w"
          [attr.height]="r.h"
          rx="4"
        />
      }
      @for (f of v.figures; track f.key) {
        <svg:text
          class="ole-health-figure"
          [attr.data-over]="f.over ? 'true' : null"
          [attr.x]="f.at[0]"
          [attr.y]="f.at[1]"
          [attr.text-anchor]="f.anchor"
        >{{ f.text }}</svg:text>
      }
      @for (m of v.markers; track m.key) {
        <svg:g
          [attr.class]="m.severity === 'info' ? 'ole-health-marker ole-health-note' : 'ole-health-marker'"
          [attr.data-severity]="m.severity"
          [attr.transform]="'translate(' + m.at[0] + ' ' + m.at[1] + ')'"
          (pointerdown)="onMarkerDown($event, m)"
        >
          <svg:title>{{ m.title }}</svg:title>
          <svg:circle [attr.r]="m.severity === 'info' ? 3.5 : 5" />
          @if (m.severity !== 'info') {
            <svg:text y="2.6" text-anchor="middle">!</svg:text>
          }
        </svg:g>
      }
    }
  `,
})
export class SldHealthLayer {
  private readonly store = injectEditorStore();
  private readonly i18n = inject(SldI18n);
  private readonly on = fromStore(usePanels, (s) => s.healthMarkers);
  private readonly panelOpen = fromStore(usePanels, (s) => s.healthOpen);
  private readonly focus = fromStore(usePanels, (s) => s.healthFocus);
  private readonly readOnly = select((s) => s.readOnly);
  private readonly internal = select((s) => s.internal);
  private readonly report = select((s) => healthFor(s.diagram, s.internal));

  protected readonly vm = computed<HealthVm | null>(() => {
    const report = this.report();
    if (!this.on() || this.readOnly() || !report.hasModel) return null;
    const internal = this.internal();
    const panelOpen = this.panelOpen();
    const focus = this.focus();
    const t = this.i18n.t.bind(this.i18n);

    const markers: MarkerVm[] = [];
    for (const issue of report.issues) {
      if (issue.dismissed || (issue.severity === 'info' && !panelOpen)) continue;
      const title = issueText(t, internal, issue);
      for (const target of issue.targets.slice(0, 24)) {
        if (markers.length >= MAX_MARKERS) break;
        const at = markerPoint(internal, target);
        if (at) {
          markers.push({
            key: `${issue.id}|${target}`,
            at,
            severity: issue.severity,
            issueId: issue.id,
            code: issue.code,
            target,
            title,
          });
        }
      }
    }

    // Load totals are single-line only (see HealthControls).
    const loads = internal.diagramType === 'circuit' ? [] : report.loads;
    const figures = loads.flatMap((l): FigureVm[] => {
      // Nothing rated yet: a "0 kW" on the drawing would read as a result.
      // The panel still says how many loads are missing a rating.
      if (l.known === 0) return [];
      const box = targetBox(internal, l.targetId);
      if (!box) return [];
      const kw = Math.round(l.knownKW);
      const pct = l.loadingPct === undefined ? '' : ` · ${Math.round(l.loadingPct)}%`;
      const partial =
        l.known < l.total ? ` · ${t('health.figurePartial', { k: l.known, t: l.total })}` : '';
      const isBus =
        internal.buses.has(l.targetId) || internal.elements.get(l.targetId)?.element.kind === 'busbar';
      const text = `Σ ${kw} kW${pct}${partial}`;
      const over = (l.loadingPct ?? 0) > 100;
      // Buses: above the left end.
      if (isBus) return [{ key: l.targetId, at: [box.minX, box.minY - 5], anchor: 'start', text, over }];
      // Devices: left of the symbol, clear of the name/params block, which sits
      // on the right — unless a neighbour is there (two transformers side by
      // side: the figure landed on the first one's labels). Then below it.
      const midY = (box.minY + box.maxY) / 2;
      const w = text.length * FIGURE_CHAR_W;
      const left = { minX: box.minX - 4 - w, maxX: box.minX - 4, minY: midY - 8, maxY: midY + 3 };
      const blocked = [...internal.elements.keys()].some((id) => {
        if (id === l.targetId) return false;
        const b = targetBox(internal, id);
        // Count the neighbour's own label block, to its right.
        return !!b && b.minX < left.maxX && b.maxX + LABEL_W > left.minX && b.minY < left.maxY && b.maxY > left.minY;
      });
      const at: [number, number] = blocked ? [box.maxX + 2, box.maxY + 9] : [box.minX - 4, midY];
      return [{ key: l.targetId, at, anchor: blocked ? 'start' : 'end', text, over }];
    });

    const focused: HealthIssue | undefined = focus ? report.issues.find((i) => i.id === focus) : undefined;
    const rings = (focused?.targets ?? []).slice(0, 24).flatMap((id): RingVm[] => {
      const b = targetBox(internal, id);
      if (!b) return [];
      const pad = 6;
      return [
        {
          key: `${focus}|${id}`,
          x: b.minX - pad,
          y: b.minY - pad,
          w: b.maxX - b.minX + pad * 2,
          h: b.maxY - b.minY + pad * 2,
        },
      ];
    });

    return { markers, figures, rings };
  });

  protected onMarkerDown(e: PointerEvent, m: MarkerVm): void {
    if (e.button !== 0) return;
    e.stopPropagation();
    const st = this.store.getState();
    const target = m.target;
    if (st.internal.elements.has(target) || st.internal.buses.has(target) || st.internal.junctions.has(target)) {
      st.setSelection([target]);
    }
    usePanels.getState().setHealthOpen(true, m.issueId);
    useHostActions.getState().onHealthEvent?.({ type: 'open', issueId: m.issueId, code: m.code });
  }
}
