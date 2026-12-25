/**
 * Port of the React original's `canvas/WirePreview.tsx`.
 *
 * Dashed line from the wire-drag origin to the current cursor while the wire
 * tool is mid-drag. The origin may be an existing terminal/bus/junction or a
 * free point in space (which will mint a junction on release). When the cursor
 * is over a valid drop target, a ring + dot marks the exact landing point; a
 * hollow ring marks a spot where a release would create a new junction.
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  inject,
  signal,
} from '@angular/core';
import { select } from '../../store/store-signal';
import {
  getWireTarget,
  subscribeWireTarget,
  type WireTarget,
} from '../../../core/canvas/wire-target-bus';

@Component({
  selector: 'g[sld-wire-preview]',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (vm(); as v) {
      <svg:g class="ole-wire-preview" pointer-events="none">
        <svg:line
          [attr.x1]="v.fx"
          [attr.y1]="v.fy"
          [attr.x2]="v.endX"
          [attr.y2]="v.endY"
          class="ole-wire-preview-line"
        />
        <svg:circle [attr.cx]="v.fx" [attr.cy]="v.fy" r="4" class="ole-wire-preview-anchor" />
        @if (v.target; as t) {
          <svg:circle
            [attr.cx]="t.world[0]"
            [attr.cy]="t.world[1]"
            [attr.r]="t.isBus ? 7 : 8"
            class="ole-wire-preview-target-ring"
            [attr.data-create]="v.willCreate ? 'true' : null"
          />
          @if (!v.willCreate) {
            <svg:circle
              [attr.cx]="t.world[0]"
              [attr.cy]="t.world[1]"
              [attr.r]="t.isBus ? 3 : 4"
              class="ole-wire-preview-target-dot"
            />
          }
        }
      </svg:g>
    }
  `,
})
export class SldWirePreview {
  private readonly dragFrom = select((s) => s.wireDragFrom);
  private readonly cursor = select((s) => s.cursorSvg);
  private readonly target = signal<WireTarget | null>(getWireTarget());

  constructor() {
    const unsub = subscribeWireTarget((t) => this.target.set(t));
    inject(DestroyRef).onDestroy(unsub);
  }

  protected readonly vm = computed(() => {
    const dragFrom = this.dragFrom();
    const cursor = this.cursor();
    const target = this.target();
    if (!dragFrom || !cursor) return null;
    const fromWorld = dragFrom.world;

    // If we have a valid target, end the dashed line on it (snaps preview to
    // the actual landing point). Otherwise follow the raw cursor.
    const endX = target?.world[0] ?? cursor[0];
    const endY = target?.world[1] ?? cursor[1];
    const willCreate = target?.create === 'junction';
    return { fx: fromWorld[0], fy: fromWorld[1], endX, endY, target, willCreate };
  });
}
