import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { DecimalPipe } from '@angular/common';

import { Captures, offAt, placeIn } from './captures';
import { PANEL_STYLES } from './panel-styles';
import { Match } from './scene-api';

const ENOUGH = 4; // points, from which the errors say something about the place in between
const DOUBTFUL = 0.3; // metres that a point may be off, by the others, before one should look at it again

/** Finds the place of a capture: what is clicked in its photographs is then clicked in the model of the network. */
@Component({
  selector: 'app-capture-placing',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DecimalPipe],
  template: `
    @if (captures.placing(); as p) {
      <section class="panel" data-testid="capture-placing" [attr.data-step]="p.seen ? 'model' : 'photographs'" aria-label="Place a capture">
        <header><h3>Place {{ p.capture.name }}</h3><button type="button" class="close" aria-label="Cancel" (click)="captures.placing.set(null)">&times;</button></header>
        <p class="step" role="status">
          <b>{{ p.points.length + 1 }}</b>
          @if (p.seen) { <span>Now click <strong>the same thing in the model</strong>, or its place on the map.</span> }
          @else { <span>Click something <strong>in the photographs</strong> that the network has too, such as the foot of a pole.</span> }
        </p>
        @if (p.seen) {
          <form (submit)="$event.preventDefault(); type(where.value)">
            <input #where type="text" placeholder="or type latitude, longitude" aria-label="Latitude, longitude" />
            <button type="submit" class="plain">Set</button>
          </form>
          <button type="button" class="plain" (click)="captures.look(null)">Click again in the photographs</button>
        }
        @if (p.points.length) {
          <table>
            @for (m of p.points; track $index) {
              <tr [class.doubtful]="m === doubtful()">
                <th scope="row">{{ $index + 1 }}</th>
                <td class="name">{{ nameOf(m) }}</td>
                <td>@if (p.points.length < enough) {} @else if (m.error_m === undefined) { … } @else { {{ offAt(m) | number: '1.2-2' }} m }</td>
                <td><button type="button" class="close" [attr.aria-label]="'Remove point ' + ($index + 1)" (click)="captures.withoutPoint($index)">&times;</button></td>
              </tr>
            }
          </table>
        }
        <p data-testid="capture-verdict">{{ verdict() }}</p>
        @if (doubtful(); as m) {
          <p class="warn">Point {{ p.points.indexOf(m) + 1 }} does not fit the others. Was the same thing clicked both times?</p>
        }
        @if (captures.problem(); as problem) { <p class="warn" role="alert">{{ problem }}</p> }
        <button type="button" class="main" [disabled]="!p.points.length || !!p.seen" (click)="captures.save()">Save this place</button>
      </section>
    }
  `,
  styles: [PANEL_STYLES, `
    :host { display: contents; }
    .step { display: flex; gap: 8px; align-items: flex-start; padding: 7px 9px; border-radius: 8px; background: var(--brand-soft); color: #1f2a37; }
    .step b { flex: none; width: 18px; height: 18px; border-radius: 50%; background: #7048e8; color: #fff; font-size: 11px; line-height: 18px; text-align: center; }
    form { display: flex; gap: 8px; }
    table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
    th, td { padding: 2px 6px 2px 0; text-align: right; font-weight: 400; white-space: nowrap; }
    .name { width: 100%; max-width: 0; text-align: left; overflow: hidden; text-overflow: ellipsis; }
    td:last-child { padding-right: 0; }
    .doubtful, .warn { color: #a05a00; }
  `],
})
export class CapturePlacingComponent {
  protected readonly captures = inject(Captures);
  protected readonly enough = ENOUGH;
  protected readonly offAt = offAt;

  protected readonly verdict = computed(() => {
    const { points, placement: p } = this.captures.placing()!;
    if (!points.length) {
      return p.by === 'photos' ? 'So far it lies where its photos were taken. Points place it more exactly.'
        : `Four points or more, far apart, tell where it lies and how well it fits.`;
    }
    if (points.length === 1) return 'One point only moves it. A second one turns it, too.';
    if (points.length < ENOUGH) return `${ENOUGH - points.length} more, and it can be told how well it fits.`;
    return points.some((m) => m.error_m === undefined) ? '' : `Off by ${Math.max(...points.map(offAt)).toFixed(2)} m at most, each point judged by the others.`;
  });
  /** The point that fits the others worst, when it is worth another look. */
  protected readonly doubtful = computed(() => {
    const points = this.captures.placing()?.points ?? [];
    const [worst] = [...points].sort((a, b) => offAt(b) - offAt(a));
    return points.length >= ENOUGH && offAt(worst) > DOUBTFUL ? worst : null;
  });
  protected readonly nameOf = ({ name, lat, lon }: Match): string => name || `${lat.toFixed(6)}, ${lon.toFixed(6)}`;

  protected type(text: string): void {
    const at = placeIn(text);
    if (at) void this.captures.match({ lon: at[0], lat: at[1], name: '' });
    else this.captures.problem.set(NO_PLACE);
  }
}

export const NO_PLACE = 'Write the latitude and then the longitude in degrees, as in 45.0352, -93.4158';
