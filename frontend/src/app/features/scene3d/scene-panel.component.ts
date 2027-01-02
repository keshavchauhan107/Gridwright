import { ChangeDetectionStrategy, Component, computed, effect, inject, input, model, output, signal, untracked } from '@angular/core';
import { DecimalPipe } from '@angular/common';

import { rowsOf, titleOf } from './elements';
import { ElementRef } from './engine/glb';
import { PANEL_STYLES } from './panel-styles';
import { Assumption, CaptureInfo, Clearance, Credit, ElementDetail, PlacedElement, SceneApi, SceneInfo } from './scene-api';
import { SceneCapturesComponent } from './scene-captures.component';
import { SceneClearancesComponent } from './scene-clearances.component';
import { Ground } from './scene-map';

/** What is open beside the scene: how it is shown, what in it was derived, where conductors are too close, or photographs. */
export type ScenePanel = 'settings' | 'assumed' | 'clearances' | 'captures' | null;

const PAGE = 20;

/** Beside the scene: the measures of the selected element, and what is open. */
@Component({
  selector: 'app-scene-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DecimalPipe, SceneClearancesComponent, SceneCapturesComponent],
  template: `
    @if (detail(); as d) {
      <section class="panel card" data-testid="scene-element" [attr.data-kind]="d.kind" [attr.data-id]="d.id" aria-label="Selected element">
        <header>
          <div><small>{{ title(d, d.facts).kind }}</small> @if (title(d).id) { <strong>{{ title(d).id }}</strong> }</div>
          <button type="button" class="close" aria-label="Deselect" (click)="dismiss.emit()">&times;</button>
        </header>
        <table>
          @for (r of rows(); track r.label) { <tr><th scope="row">{{ r.label }}</th><td>{{ r.value }}</td></tr> }
        </table>
        @if (d.derived.length) {
          <details>
            <summary>{{ d.derived.length === 1 ? 'One thing here is' : d.derived.length + ' things here are' }} assumed</summary>
            @for (a of d.derived; track a.rule) { <p class="indent">{{ a.text }}</p> }
          </details>
        }
      </section>
    }
    @if (open() === 'settings') {
      <section class="panel" data-testid="scene-settings" aria-label="3D settings">
        <header><h3>3D settings</h3><button type="button" class="close" aria-label="Close" (click)="closed.emit()">&times;</button></header>
        <div class="segmented" role="group" aria-label="Ground">
          @for (g of grounds(); track g.id) {
            <button type="button" [class.on]="ground() === g.id" [attr.aria-pressed]="ground() === g.id" (click)="ground.set(g.id)">{{ g.label }}</button>
          }
        </div>
        <label><input type="checkbox" [checked]="buildings()" (change)="buildings.set(!buildings())" /> Buildings</label>
        <label><input type="checkbox" [checked]="lowVoltage()" (change)="lowVoltage.set(!lowVoltage())" /> Low-voltage lines</label>
        <label><input type="checkbox" [checked]="phases() && !study()" [disabled]="study()" (change)="phases.set(!phases())" /> Conductors in phase colours
          @if (study()) { <span class="legend">not with a study</span> }
          @else if (phases()) { <span class="legend"><i class="a"></i>A <i class="b"></i>B <i class="c"></i>C</span> }</label>
      </section>
    }
    @if (open() === 'clearances') {
      <app-scene-clearances [scene]="scene()" [feeder]="feeder()" [feeders]="feeders()" (show)="clearance.emit($event)" (closed)="closed.emit()" />
    }
    @if (open() === 'captures') {
      <app-scene-captures [centre]="centre()" (go)="capture.emit($event)" (closed)="closed.emit()" />
    }
    @if (open() === 'assumed') {
      <section class="panel" data-testid="scene-assumed" aria-label="What is assumed">
        <header><h3>What is assumed</h3><button type="button" class="close" aria-label="Close" (click)="closed.emit()">&times;</button></header>
        @if (scene(); as s) {
          <p>Positions, types, sizes and phases come from the network data. Where the data says nothing, this was filled in:</p>
          @for (a of assumptions(); track a.rule) {
            <details [attr.data-rule]="a.rule" (toggle)="expand(a, $any($event.target).open)">
              <summary>{{ a.text }} <b>{{ a.elements | number }}</b></summary>
              @if (a.source; as from) {
                <p class="indent">From: @if (from.url) { <a [href]="from.url" target="_blank" rel="noopener">{{ from.title }}</a> } @else { {{ from.title }} }</p>
              }
              @if (rule() === a.rule) {
                @for (e of elements(); track $index) {
                  <button type="button" class="element" (click)="show.emit(e)">{{ title(e).kind }} {{ title(e).id }}</button>
                }
                @if (elements().length < total()) { <button type="button" class="next" (click)="page()">Show more</button> }
              }
            </details>
          } @empty { @if (loaded()) { <p>Nothing.</p> } }
          @if (buildings()) { <p>Buildings are those of OpenStreetMap. Without a known height they have 3.66 m per floor, or 5 m in all.</p> }
          @if (missing(); as m) { <p>Not drawn: {{ m }}.</p> }
          @if (credits().length) {
            <details><summary>Sources and credits</summary>
              @for (c of credits(); track $index) {
                <p class="indent">{{ c.what }}: @if (c.url) { <a [href]="c.url" target="_blank" rel="noopener">{{ c.text }}</a> } @else { {{ c.text }} }</p>
              }
            </details>
          }
        } @else { <p>The scene is not open yet.</p> }
      </section>
    }
  `,
  styles: [PANEL_STYLES, `
    /* on the right beside the tools, below the view switch, above the compass and the view bar */
    :host { position: absolute; top: 56px; right: 52px; z-index: 5; display: flex; flex-direction: column; gap: 10px; pointer-events: none;
      width: 300px; max-width: calc(100% - 64px); max-height: calc(100% - 180px); }
    .card { flex: none; max-height: 60%; }
    table { border-collapse: collapse; width: 100%; font-variant-numeric: tabular-nums; }
    th { text-align: left; font-weight: 400; color: #6b7480; padding: 2px 8px 2px 0; white-space: nowrap; }
    td { text-align: right; padding: 2px 0; }
    label { display: flex; align-items: center; gap: 7px; cursor: pointer; }
    .legend { margin-left: auto; color: #4a5361; white-space: nowrap; }
    .legend i { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin: 0 2px 0 5px; }
    .legend .a { background: #d9480f; } .legend .b { background: #d4a106; } .legend .c { background: #1c7ed6; }
    .element { white-space: nowrap; }
  `],
})
export class ScenePanelComponent {
  private readonly api = inject(SceneApi);

  readonly scene = input.required<SceneInfo | null>();
  readonly element = input.required<ElementRef | null>();
  readonly open = input.required<ScenePanel>();
  /** The open feeder, and how many the scene shows. */
  readonly feeder = input.required<string | null>();
  readonly feeders = input.required<number>();
  /** The results of a study colour the lines. */
  readonly study = input.required<boolean>();
  readonly grounds = input.required<{ id: Ground; label: string }[]>();
  readonly ground = model.required<Ground>();
  readonly buildings = model.required<boolean>();
  readonly lowVoltage = model.required<boolean>();
  readonly phases = model.required<boolean>();
  /** Where the map looks. */
  readonly centre = input.required<() => [number, number]>();
  readonly show = output<PlacedElement>();
  readonly clearance = output<Clearance | null>();
  readonly capture = output<CaptureInfo>();
  readonly dismiss = output<void>();
  readonly closed = output<void>();

  protected readonly assumptions = signal<Assumption[]>([]);
  protected readonly credits = signal<Credit[]>([]);
  protected readonly loaded = signal(false);
  protected readonly rule = signal('');
  protected readonly elements = signal<PlacedElement[]>([]);
  protected readonly total = signal(0);
  /** Null also for what does not stand in the scene, such as buried cables: their properties are in the drawer. */
  protected readonly detail = signal<ElementDetail | null>(null);
  protected readonly rows = computed(() => rowsOf(this.detail()?.facts ?? {}));
  protected readonly missing = computed(() =>
    Object.entries(this.scene()?.not_drawn ?? {}).map(([what, count]) => `${count} ${what}`).join(', '));
  protected readonly title = titleOf;

  constructor() {
    effect((onCleanup) => {
      const [scene, element] = [this.scene(), this.element()];
      let current = true;
      onCleanup(() => (current = false));
      if (!scene || !element) this.detail.set(null);
      else this.api.element(scene.id, element).then((d) => current && this.detail.set(d), () => current && this.detail.set(null));
    });
    effect(() => {
      const scene = this.scene();
      if (scene && this.open() === 'assumed') untracked(() => void this.load(scene.id));
    });
  }

  private async load(scene: string): Promise<void> {
    this.rule.set('');
    this.loaded.set(false);
    const [assumptions, credits] = await Promise.all([this.api.assumptions(scene).catch(() => []), this.api.credits().catch(() => [])]);
    if (scene !== this.scene()?.id) return;
    this.assumptions.set(assumptions.sort((a, b) => (b.elements ?? 0) - (a.elements ?? 0)));
    this.credits.set(credits);
    this.loaded.set(true);
  }

  protected expand(a: Assumption, open: boolean): void {
    if (!open || this.rule() === a.rule) return;
    this.rule.set(a.rule);
    this.elements.set([]);
    this.total.set(0);
    void this.page();
  }

  protected async page(): Promise<void> {
    const [scene, rule] = [this.scene(), this.rule()];
    if (!scene) return;
    const found = await this.api.derived(scene.id, rule, this.elements().length, PAGE).catch(() => null);
    if (!found || rule !== this.rule() || scene.id !== this.scene()?.id) return;
    this.total.set(found.total);
    this.elements.update((e) => [...e, ...found.elements]);
  }
}
