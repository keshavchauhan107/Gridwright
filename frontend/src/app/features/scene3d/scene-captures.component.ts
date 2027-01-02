import { ChangeDetectionStrategy, Component, DestroyRef, inject, input, output, signal } from '@angular/core';
import { PercentPipe } from '@angular/common';

import { CapturePlacingComponent, NO_PLACE } from './capture-placing.component';
import { Captures, creditOf, offAt, placeIn } from './captures';
import { PANEL_STYLES } from './panel-styles';
import { CaptureInfo } from './scene-api';

/** The photographed places: which are shown, how well they lie, and how others are added, placed and deleted. */
@Component({
  selector: 'app-scene-captures',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [PercentPipe, CapturePlacingComponent],
  template: `
    @if (captures.placing()) { <app-capture-placing /> }
    @else {
      <section class="panel" data-testid="scene-captures" aria-label="Captures">
        <header><h3>Captures</h3><button type="button" class="close" aria-label="Close" (click)="closed.emit()">&times;</button></header>
        <p>Places that were photographed from all sides. They show what really stands there; the model is drawn over them.</p>
        @for (c of captures.all(); track c.id) {
          <div class="capture" [attr.data-id]="c.id" [attr.data-status]="c.status">
            @if (c.status === 'done') {
              <label><input type="checkbox" [checked]="!!c.placement && !captures.hidden().has(c.id)" [disabled]="!c.placement" (change)="captures.toggle(c.id)" />
                <strong>{{ c.name }}</strong></label>
              <small>{{ placeOf(c) }}</small>
              @if (creditOf(c); as by) {
                <small>@if (by.url) { <a [href]="by.url" target="_blank" rel="noopener">{{ by.text }}</a> } @else { {{ by.text }} }</small>
              }
              <div class="row">
                @if (c.bounds) { <button type="button" class="plain" (click)="go.emit(c)">Go there</button> }
                <button type="button" class="plain" (click)="captures.place(c, centre()())">Place…</button>
                <button type="button" class="plain" (click)="remove(c)">Delete</button>
              </div>
            } @else if (c.status === 'failed') {
              <strong>{{ c.name }}</strong>
              <p class="warn" role="alert">{{ c.error?.message }}</p>
              <button type="button" class="plain" (click)="captures.delete(c.id)">Remove</button>
            } @else {
              <strong>{{ c.name }}</strong>
              <small role="status">{{ c.step ?? 'Waiting' }}… {{ c.progress ?? 0 | percent }}</small>
              <progress [value]="c.progress ?? 0" [attr.aria-label]="'Preparing ' + c.name"></progress>
            }
          </div>
        } @empty { <p>There is none yet.</p> }
        @if (captures.shown().length) {
          <label class="strength">Photographs
            <input type="range" min="0" max="1" step="0.05" [value]="captures.opacity()" (input)="captures.opacity.set(+$any($event.target).value)" /></label>
        }
        @if (captures.sending(); as s) {
          <div class="capture" data-testid="capture-sending">
            <small role="status">Sending {{ s.name }}… {{ s.share | percent }}</small>
            <progress [value]="s.share" aria-label="Sending the file"></progress>
            <button type="button" class="plain" (click)="captures.stopSending()">Stop</button>
          </div>
        } @else {
          <details #adding class="capture">
            <summary>Add a capture</summary>
            <form #form (submit)="$event.preventDefault(); add(form, name.value, credit.value, origin.value); adding.open = !file()">
              <label class="field">File with Gaussian splats (PLY, SPZ or SOG)
                <input type="file" accept=".ply,.spz,.sog" required (change)="file.set($any($event.target).files[0] ?? null)" /></label>
              <label class="field">Name <input #name type="text" maxlength="200" [placeholder]="nameOf(file())" /></label>
              <label class="field">Who made it, and the licence <input #credit type="text" maxlength="1000" /></label>
              <label class="field">Latitude, longitude of its origin, if its axes look east, north and up
                <input #origin type="text" placeholder="unknown: it is placed with points" /></label>
              <p>Faces and number plates must be blurred before, and the owner has to agree.</p>
              <button type="submit" class="main" [disabled]="!file()">Add</button>
            </form>
          </details>
        }
        @if (captures.problem(); as problem) { <p class="warn" role="alert">{{ problem }}</p> }
      </section>
    }
  `,
  styles: [PANEL_STYLES, `
    :host { display: contents; }
    .capture { display: flex; flex-direction: column; gap: 3px; padding-top: 7px; border-top: 1px solid #eef0f2; }
    details.capture { display: block; }
    form { display: flex; flex-direction: column; gap: 7px; margin-top: 7px; }
    label { display: flex; align-items: flex-start; gap: 7px; cursor: pointer; }
    label.field { flex-direction: column; gap: 3px; color: #4a5361; }
    .strength { align-items: center; }
    .strength input { flex: 1; min-width: 0; accent-color: var(--brand); }
    strong, small { min-width: 0; overflow-wrap: anywhere; }
    small { color: #6b7480; font-size: 11.5px; line-height: 1.35; }
    small a { color: inherit; }
    .row { display: flex; gap: 14px; }
    progress { width: 100%; height: 6px; accent-color: var(--brand); }
    .warn { color: #a05a00; }
  `],
})
export class SceneCapturesComponent {
  protected readonly captures = inject(Captures);

  /** Where the map looks: there a capture lies until its place is known. */
  readonly centre = input.required<() => [number, number]>();
  readonly go = output<CaptureInfo>();
  readonly closed = output<void>();

  protected readonly file = signal<File | null>(null);
  protected readonly creditOf = creditOf;

  constructor() {
    inject(DestroyRef).onDestroy(() => this.captures.placing.set(null));
  }

  protected readonly nameOf = (file: File | null): string => file?.name.replace(/\.\w+$/, '') ?? '';

  /** How it came to its place, and how good that is. */
  protected placeOf({ placement: p }: CaptureInfo): string {
    if (!p) return 'Not placed yet';
    if (p.by === 'photos') return 'Placed by the positions of its photos';
    if (p.by === 'hand') return 'Only roughly placed';
    return p.enough_points ? `Placed with ${p.points.length} points, off by ${Math.max(...p.points.map(offAt)).toFixed(2)} m at most`
      : `Placed with ${p.points.length === 1 ? 'one point' : `${p.points.length} points`}: too few to tell how well`;
  }

  protected remove(c: CaptureInfo): void {
    if (confirm(`Delete the capture "${c.name}"? This cannot be undone.`)) void this.captures.delete(c.id);
  }

  protected add(form: HTMLFormElement, name: string, credit: string, origin: string): void {
    const [file, known] = [this.file(), origin.trim() ? placeIn(origin) : null];
    if (!file) return;
    if (origin.trim() && !known) {
      this.captures.problem.set(NO_PLACE);
      return;
    }
    const [lon, lat] = known ?? this.centre()();
    void this.captures.add(file, { name: name.trim() || this.nameOf(file), credit: credit.trim(), lon, lat, georeferenced: !!known });
    form.reset();
    this.file.set(null);
  }
}
