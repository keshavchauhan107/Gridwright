import { ChangeDetectionStrategy, Component, DestroyRef, computed, effect, inject, input, output, signal, untracked } from '@angular/core';
import { DecimalPipe } from '@angular/common';

import { PANEL_STYLES } from './panel-styles';
import { Clearance, ClearanceReport, SceneApi, SceneInfo } from './scene-api';

const PAGE = 25;

/** Where conductors are too close to the ground or to a building: by rule, and of each the surest and worst first. */
@Component({
  selector: 'app-scene-clearances',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DecimalPipe],
  template: `
    <section class="panel" data-testid="scene-clearances" aria-label="Clearances">
      <header><h3>Clearances</h3><button type="button" class="close" aria-label="Close" (click)="closed.emit()">&times;</button></header>
      @if (feeders() > 1 && feeder()) {
        <div class="segmented" role="group" aria-label="Feeders">
          <button type="button" [class.on]="!all()" [attr.aria-pressed]="!all()" [title]="feeder()" (click)="all.set(false)">{{ feeder() }}</button>
          <button type="button" [class.on]="all()" [attr.aria-pressed]="all()" (click)="all.set(true)">All {{ feeders() }} feeders</button>
        </div>
      }
      @if (report(); as r) {
        <p>
          @if (r.total) {
            {{ r.total | number }} places on {{ checked() | number }} spans are too close when the conductors hang lowest. Poles, heights and
            buildings are partly assumed: a finding says where to look.
          } @else if (checked()) { None of {{ checked() | number }} spans is too close, also when its conductors hang lowest. }
          @else { There are no overhead lines, so there is nothing to check. }
        </p>
        @if (!checked()) {} @else if (!r.surroundings.used) { <p class="warn">Without a map, streets and buildings were not checked.</p> }
        @else if (r.surroundings.missing) { <p class="warn">A part of the map could not be loaded: streets and buildings are missing there.</p> }
        @for (group of r.rules; track group.rule) {
          <details [attr.data-rule]="group.rule" (toggle)="expand(group.rule, $any($event.target).open)">
            <summary>{{ group.text }} <b>{{ group.findings | number }}</b></summary>
            @if (rule() === group.rule) {
              @for (f of findings(); track $index) {
                <button type="button" class="element" [class.on]="f === chosen()" [attr.aria-expanded]="f === chosen()" (click)="choose(f)">
                  {{ f.text }} @if (f.doubts.length) { <i>doubtful</i> } <small>{{ f.span }}</small>
                </button>
                @if (f === chosen()) {
                  <ul data-testid="clearance-detail">
                    @for (s of f.suggestions; track s.text) { <li class="help">{{ s.text }}</li> }
                    @for (d of f.doubts; track d) { <li>{{ d }}</li> }
                    @if (r.sources[f.voltage]; as from) { <li>Rule from <a [href]="from.url" target="_blank" rel="noopener" [title]="from.title">{{ short(from.title) }}</a></li> }
                  </ul>
                }
              }
              @if (findings().length < group.findings) { <button type="button" class="next" (click)="page()">Show more</button> }
            }
          </details>
        }
        <details>
          <summary>How this was checked</summary>
          @for (note of r.notes; track note) { <p class="indent">{{ note }}.</p> }
        </details>
      } @else if (problem()) {
        <p role="alert">{{ problem() }}</p>
        <button type="button" class="next" (click)="load()">Try again</button>
      } @else {
        <p role="status"><span class="spinner"></span> Measuring how far the conductors are from the ground, streets and buildings.
          @if (!only()) { The first time this can take half a minute… }</p>
      }
    </section>
  `,
  styles: [PANEL_STYLES, `
    :host { display: contents; } /* its section scrolls as the other panels do */
    .element { padding: 4px 6px 4px 14px; border-radius: 6px; }
    .element.on { background: #eef4fb; }
    small { display: block; color: #6b7480; font-size: 11px; overflow: hidden; text-overflow: ellipsis; }
    i { color: #a05a00; font-style: normal; font-size: 11px; }
    ul { margin: 2px 0 6px; padding: 0 6px 0 28px; font-size: 11.5px; color: #4a5361; display: grid; gap: 2px; overflow-wrap: anywhere; }
    .help { color: var(--brand-ink); font-weight: 600; }
    .warn { color: #a05a00; }
    .spinner { display: inline-block; vertical-align: -2px; width: 12px; height: 12px; border-radius: 50%; border: 2px solid #d7e9df;
      border-top-color: var(--brand); animation: clearance-spin .8s linear infinite; }
    @keyframes clearance-spin { to { transform: rotate(360deg); } }
    @media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
  `],
})
export class SceneClearancesComponent {
  private readonly api = inject(SceneApi);

  readonly scene = input.required<SceneInfo | null>();
  /** The open feeder, and how many the scene shows. */
  readonly feeder = input.required<string | null>();
  readonly feeders = input.required<number>();
  /** The chosen finding, or null when there is none any more. */
  readonly show = output<Clearance | null>();
  readonly closed = output<void>();

  protected readonly all = signal(false);
  protected readonly report = signal<ClearanceReport | null>(null);
  protected readonly problem = signal('');
  protected readonly rule = signal('');
  protected readonly findings = signal<Clearance[]>([]);
  protected readonly chosen = signal<Clearance | null>(null);
  protected readonly checked = computed(() => Object.values(this.report()?.checked ?? {}).reduce((sum, n) => sum + n, 0));
  /** The feeder that is reported on; undefined = the whole scene. */
  protected readonly only = computed(() => (this.feeders() > 1 && !this.all() ? (this.feeder() ?? undefined) : undefined));
  private asking = new AbortController();

  constructor() {
    effect(() => {
      this.scene();
      this.only();
      untracked(() => void this.load());
    });
    inject(DestroyRef).onDestroy(() => this.asking.abort());
  }

  protected async load(): Promise<void> {
    this.asking.abort();
    const { signal } = (this.asking = new AbortController());
    this.report.set(null);
    this.problem.set('');
    this.rule.set('');
    if (this.chosen()) this.choose(null);
    const scene = this.scene();
    if (!scene) return;
    try {
      const report = await this.api.clearances(scene.id, { feeder: this.only(), limit: 0 }, signal);
      if (!signal.aborted) this.report.set(report);
    } catch (error) {
      if (!signal.aborted) this.problem.set(error instanceof Error ? error.message : 'The clearances could not be checked');
    }
  }

  protected expand(rule: string, open: boolean): void {
    if (!open || this.rule() === rule) return;
    this.rule.set(rule);
    this.findings.set([]);
    void this.page();
  }

  protected async page(): Promise<void> {
    const [scene, rule, { signal }] = [this.scene(), this.rule(), this.asking];
    if (!scene) return;
    const part = { feeder: this.only(), rule, offset: this.findings().length, limit: PAGE };
    const found = await this.api.clearances(scene.id, part, signal).catch(() => null);
    if (found && !signal.aborted && rule === this.rule()) this.findings.update((f) => [...f, ...found.findings]);
  }

  /** Goes to a finding; chosen again, it is let go. */
  protected choose(f: Clearance | null): void {
    this.chosen.update((now) => (now === f ? null : f));
    this.show.emit(this.chosen());
  }

  /** The number of a standard, which comes before its title. */
  protected readonly short = (title: string): string => title.split(', ')[0];
}
