/**
 * Port of the React original's `canvas/PlaceGhost.tsx`.
 *
 * Half-transparent preview of the kind being placed, following the cursor
 * during the place tool.
 *
 * The cursor "carries" one of the new element's terminals (the tap-side
 * pin — same one `dropElement` snaps to a bus, and the same one used for
 * free-placement). Visually this means the pointer touches the pin you'd
 * expect to drop onto a wire/bus, not the element's centroid.
 *
 * In drag-from-terminal mode (`placeFromTerminal != null`) we additionally
 * draw a dashed wire from the source terminal to the pin it will connect to
 * (one per pole for a multi-pole pair) — same visual language as
 * `WirePreview`, so the user sees the connections committed on release.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import { select } from '../../store/store-signal';
import { SvgContentDirective } from '../../shared/svg-content.directive';
import {
  freePlacementAt,
  planPlaceFromTerminal,
  type PlaceLink,
} from '../../../core/canvas/drop-on-bus';

@Component({
  selector: 'g[sld-place-ghost]',
  imports: [SvgContentDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (vm(); as v) {
      <svg:g class="ole-place-ghost-group" pointer-events="none">
        @for (l of v.links; track l.from + '>' + l.pin) {
          <svg:g>
            <svg:line
              [attr.x1]="l.fromWorld[0]"
              [attr.y1]="l.fromWorld[1]"
              [attr.x2]="l.pinWorld[0]"
              [attr.y2]="l.pinWorld[1]"
              class="ole-wire-preview-line"
            />
            <svg:circle
              [attr.cx]="l.fromWorld[0]"
              [attr.cy]="l.fromWorld[1]"
              r="4"
              class="ole-wire-preview-anchor"
            />
          </svg:g>
        }
        <svg:g class="ole-place-ghost" [attr.transform]="v.transform" opacity="0.5">
          <svg:g [sldSvgContent]="v.svg" />
        </svg:g>
      </svg:g>
    }
  `,
})
export class SldPlaceGhost {
  private readonly tool = select((s) => s.activeTool);
  private readonly placeKind = select((s) => s.placeKind);
  private readonly cursor = select((s) => s.cursorSvg);
  private readonly fromRef = select((s) => s.placeFromTerminal);
  // Through the compiled model, not the module-level lookup: the kind being
  // placed may be one this document defines.
  private readonly library = select((s) => s.internal.library);

  protected readonly vm = computed(() => {
    const tool = this.tool();
    const placeKind = this.placeKind();
    const cursor = this.cursor();
    const fromRef = this.fromRef();
    if (tool !== 'place' || !placeKind || !cursor) return null;
    const lib = this.library().get(placeKind);
    if (!lib) return null;

    // Same resolution as the commit, so the ghost shows exactly where the
    // element lands. Free-place: the tap-side pin on the cursor, lined up pole
    // for pole with a multi-pole device it sits under. Drag-from-terminal: the
    // pin that connects back to the source (and, for a multi-pole pair, every
    // further pole wired with it) — drawn as dashed conductors.
    let at: [number, number];
    let links: PlaceLink[] = [];
    if (fromRef) {
      const plan = planPlaceFromTerminal(lib, fromRef, cursor);
      if (!plan) return null;
      at = plan.placedAt;
      links = plan.links;
    } else {
      at = freePlacementAt(lib, cursor);
    }
    return { links, transform: `translate(${at[0]} ${at[1]})`, svg: lib.svg };
  });
}
