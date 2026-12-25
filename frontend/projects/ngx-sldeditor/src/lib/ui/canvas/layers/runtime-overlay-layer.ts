/**
 * Port of the React original's `canvas/RuntimeOverlayLayer.tsx`.
 *
 * Live-data adornments drawn over the diagram by `<sld-viewer>`:
 *
 *   - `value`  — small readout (with the tag's unit) at the symbol's
 *                bottom-right, clear of the structural label, which the
 *                library anchors at the symbol's top-right;
 *   - `badge`  — pill hanging off the top-right corner of the symbol;
 *   - `?`      — quality marker off the top-left corner when the element's
 *                data is `bad` or `stale` (the symbol itself is greyed by
 *                the stylesheet via `data-quality`).
 *
 * Both corner marks sit just OUTSIDE the box rather than centred on the
 * corner: most symbols take their wire through the top centre, and a pill
 * straddling the corner covers the wire end.
 *
 * Everything is positioned from the element's WORLD bounding box (library
 * viewBox through its placement), so a rotated or mirrored symbol keeps its
 * adornments upright and in the same corners. Buses use their geometry.
 *
 * The layer is `pointer-events: none`: adornments describe, they are never
 * click targets — a click "on" a badge lands on the symbol below it.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { transformPoint, type ResolvedPlacement } from '../../../core/compiler';
import { alarmAttr } from '../../../core/runtime/runtime-context';
import { injectRuntime, select } from '../../store/store-signal';

/** Type size of the adornments, in canvas units (labels default to 7). */
const FONT_SIZE = 6;
const BADGE_PAD_X = 3;
const BADGE_H = FONT_SIZE + 3;
const VALUE_GAP = 3;
const QUALITY_R = 4;
/** How far a corner mark overlaps the symbol box, in canvas units. */
const CORNER_OVERLAP = 2;

interface Box {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

function parseViewBox(s: string): [number, number, number, number] | null {
  const parts = s.trim().split(/\s+/).map(Number);
  if (parts.length !== 4 || parts.some((n) => Number.isNaN(n))) return null;
  return [parts[0], parts[1], parts[2], parts[3]];
}

/** World-space bbox of a library viewBox under a placement. */
function worldBox(viewBox: string, place: ResolvedPlacement): Box | null {
  const vb = parseViewBox(viewBox);
  if (!vb) return null;
  const [x, y, w, h] = vb;
  const corners: [number, number][] = [
    [x, y],
    [x + w, y],
    [x, y + h],
    [x + w, y + h],
  ];
  const box: Box = { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity };
  for (const c of corners) {
    const [px, py] = transformPoint(c, place);
    if (px < box.minX) box.minX = px;
    if (py < box.minY) box.minY = py;
    if (px > box.maxX) box.maxX = px;
    if (py > box.maxY) box.maxY = py;
  }
  return box;
}

function formatValue(v: unknown): string {
  if (v === null || v === undefined) return '';
  if (typeof v === 'number') {
    // Enough precision for a readout, no float noise ("12.300000001 A").
    return Number.isInteger(v) ? String(v) : v.toFixed(2).replace(/\.?0+$/, '');
  }
  if (typeof v === 'boolean') return v ? 'ON' : 'OFF';
  return String(v);
}

interface AdornmentVm {
  id: string;
  alarm: string | null;
  /** Value readout, bottom-right. */
  value: { text: string; x: number; y: number } | null;
  /** Badge pill, top-right. */
  badge: { text: string; transform: string; x: number; w: number } | null;
  /** Quality marker, top-left. */
  quality: { level: string; transform: string } | null;
}

@Component({
  selector: 'g[sld-runtime-overlay-layer]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'ole-rt-layer', 'pointer-events': 'none' },
  template: `
    @for (a of items(); track a.id) {
      <svg:g class="ole-rt" [attr.data-rt-for]="a.id" [attr.data-alarm]="a.alarm">
        @if (a.value; as v) {
          <svg:text class="ole-rt-value" [attr.x]="v.x" [attr.y]="v.y" text-anchor="start">{{ v.text }}</svg:text>
        }
        @if (a.badge; as b) {
          <svg:g class="ole-rt-badge" [attr.transform]="b.transform">
            <svg:rect
              [attr.x]="b.x"
              [attr.y]="badgeY"
              [attr.width]="b.w"
              [attr.height]="badgeH"
              [attr.rx]="badgeH / 2"
              class="ole-rt-badge-bg"
            />
            <svg:text x="0" y="0" text-anchor="middle" class="ole-rt-badge-text">{{ b.text }}</svg:text>
          </svg:g>
        }
        @if (a.quality; as q) {
          <svg:g class="ole-rt-quality" [attr.data-quality]="q.level" [attr.transform]="q.transform">
            <svg:circle [attr.r]="qualityR" class="ole-rt-quality-bg" />
            <svg:text x="0" y="0" text-anchor="middle" class="ole-rt-quality-text">?</svg:text>
          </svg:g>
        }
      </svg:g>
    }
  `,
})
export class SldRuntimeOverlayLayer {
  private readonly runtime = injectRuntime();
  private readonly elements = select((s) => s.internal.elements);
  private readonly layout = select((s) => s.internal.layout);
  private readonly buses = select((s) => s.internal.buses);

  protected readonly badgeH = BADGE_H;
  protected readonly badgeY = -BADGE_H / 2;
  protected readonly qualityR = QUALITY_R;

  protected readonly items = computed<AdornmentVm[]>(() => {
    const { props: runtime, units } = this.runtime();
    const ids = Object.keys(runtime);
    if (ids.length === 0) return [];
    const elements = this.elements();
    const layout = this.layout();
    const buses = this.buses();

    const out: AdornmentVm[] = [];
    for (const id of ids) {
      const rt = runtime[id];
      if (rt.visible === false) continue;
      let box: Box | null = null;
      const re = elements.get(id);
      const place = layout.get(id);
      if (re?.libraryDef && place) {
        box = worldBox(re.libraryDef.viewBox, place);
      } else {
        const rb = buses.get(id);
        if (rb) {
          const { axis, at, span } = rb.geometry;
          const half = span / 2;
          box =
            axis === 'x'
              ? { minX: at[0] - half, maxX: at[0] + half, minY: at[1] - 4, maxY: at[1] + 4 }
              : { minX: at[0] - 4, maxX: at[0] + 4, minY: at[1] - half, maxY: at[1] + half };
        }
      }
      if (!box) continue;

      // Adornments
      const unit = units[id];
      const flagged = rt.quality === 'bad' || rt.quality === 'stale';
      const valueText =
        rt.value !== undefined && rt.value !== null
          ? `${formatValue(rt.value)}${unit ? ` ${unit}` : ''}`
          : '';
      const badge = rt.badge ?? '';
      if (!flagged && !valueText && !badge) continue;

      const badgeW = badge.length * FONT_SIZE * 0.6 + BADGE_PAD_X * 2;
      out.push({
        id,
        alarm: alarmAttr(rt) ?? null,
        value: valueText ? { text: valueText, x: box.maxX + VALUE_GAP, y: box.maxY } : null,
        badge: badge
          ? {
              text: badge,
              transform: `translate(${box.maxX + badgeW / 2 - CORNER_OVERLAP} ${box.minY})`,
              x: -badgeW / 2,
              w: badgeW,
            }
          : null,
        quality: flagged
          ? {
              level: rt.quality as string,
              transform: `translate(${box.minX - QUALITY_R + CORNER_OVERLAP} ${box.minY})`,
            }
          : null,
      });
    }
    return out;
  });
}
