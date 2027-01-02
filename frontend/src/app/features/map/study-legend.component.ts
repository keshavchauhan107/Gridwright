import { DatePipe, DecimalPipe } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, effect, inject, signal } from '@angular/core';

import { ApiService } from '../../core/api.service';
import { StudyRun } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';

const OVERLAYS: Record<string, string> = {
  voltage: 'Voltage', loading: 'Loading', delta_voltage: 'Voltage change', delta_loading: 'Loading change',
  hosting_kw: 'Hosting', placements: 'Banks', fault_margin: 'Margins', fault_current: 'Fault current',
  losses: 'Losses', n1_unserved: 'Unserved if it trips', unbalance: 'Unbalance',
  thd: 'Distortion (THD)', interruptions: 'Interruptions', coordination: 'Coordination margin',
  arc_flash: 'Arc flash', voltage_dip: 'Voltage dip', yearly_losses: 'Losses per year', island: 'Island',
};
const STUDIES: Record<string, string> = {
  powerflow: 'Power flow', der_impact: 'PV and generation impact', bess_siting: 'Battery siting', contingency_n1: 'N-1 contingency',
};

/** A study type as people call it. */
function kind(type: string): string {
  const words = type.replaceAll('_', ' ');
  return STUDIES[type] ?? words.charAt(0).toUpperCase() + words.slice(1);
}

/** What the map's colours mean: the study, where it came from, its overlays, table and load levels, and earlier runs. */
@Component({
  selector: 'app-study-legend',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [DatePipe, DecimalPipe],
  styleUrl: './study-legend.component.css',
  template: `
    @if (store.study.shown(); as view) {
      @let ov = view.overlay;
      @let run = view.run;
      <div class="study-legend" data-testid="study-legend" [attr.data-overlay]="ov.name" [attr.data-study]="run.study_id"
        [class.with-findings]="store.findings().length > 0">
        @if (store.study.earlier()) {
          <div class="sl-earlier" role="status" data-testid="study-earlier">
            <strong>Earlier result</strong>
            @if (run.network_state === 'changed') {
              The network was changed after this study ran@if (run.created) { on {{ run.created | date: 'd MMM y, HH:mm' }}}.
            } @else {
              It could not be compared with the network as it is now.
            }
            <div class="sl-actions">
              <button type="button" class="go" data-testid="study-rerun" [disabled]="!!store.study.rerunning()"
                title="Run the same study on the network as it is now. This result is kept."
                (click)="store.rerunStudy(run.study_id)">{{ store.study.rerunning() ? 'Running…' : 'Run again' }}</button>
              @if (store.study.current()) {
                <button type="button" data-testid="study-back" (click)="store.closeStudy()">Back to current result</button>
              }
            </div>
          </div>
        }
        <div class="sl-head">
          <strong>{{ ov.legend.title ?? ov.name }}</strong>
          <span class="sl-unit">{{ ov.legend.unit }}</span>
          @if (ov.level !== undefined && ov.level !== null && ov.level !== 1) { <span class="sl-unit">at {{ ov.level * 100 | number: '1.0-0' }} % load</span> }
          <button type="button" class="sl-close" [title]="closeText()" [attr.aria-label]="closeText()"
            data-testid="study-legend-close" (click)="store.closeStudy()">&times;</button>
        </div>
        <div class="sl-bar" [style.background]="gradient()"></div>
        <div class="sl-ticks">@for (s of ov.legend.stops; track $index) { <span>{{ s[0] }}</span> }</div>
        @if (view.names.length > 1) {
          <div class="sl-chips" role="group" aria-label="Overlay">
            @for (n of view.names; track n) {
              <button type="button" [class.on]="n === ov.name" [attr.data-testid]="'overlay-chip-' + n"
                (click)="store.switchStudyOverlay(n, ov.level)">{{ overlayLabel(n) }}</button>
            }
          </div>
        }
        @if (view.table; as t) {
          <details open data-testid="study-table">
            <summary>{{ t.title }} <span class="sl-unit">({{ t.rows.length }})</span></summary>
            <div class="sl-scroll">
              <table>
                <thead><tr>@for (c of t.columns.slice(0, 4); track $index) { <th>{{ c }}</th> }</tr></thead>
                <tbody>
                  @for (r of t.rows.slice(0, 25); track $index) {
                    <tr [class.go]="!!r.lonlat" [attr.title]="r.lonlat ? 'Show on the map' : null" (click)="store.showStudyRow(r)"
                      [attr.data-testid]="'study-row-' + $index">
                      @for (c of r.cells.slice(0, 4); track $index) { <td>{{ c }}</td> }
                    </tr>
                  }
                </tbody>
              </table>
            </div>
          </details>
        }
        @if (view.levels.length > 1) {
          <div class="sl-chips" role="group" aria-label="Load level">
            @for (l of view.levels; track l) {
              <button type="button" [class.on]="l === (ov.level ?? 1)" [attr.data-testid]="'level-chip-' + l"
                (click)="store.switchStudyOverlay(ov.name, l)">{{ l === 1 ? 'Peak' : (l * 100 | number: '1.0-0') + ' %' }}</button>
            }
          </div>
        }
        <details data-testid="study-about">
          <summary>About this result</summary>
          <dl>
            <dt>Study</dt><dd>{{ title(run) }}</dd>
            @if (run.created) { <dt>Run</dt><dd>{{ run.created | date: 'd MMM y, HH:mm' }}</dd> }
            <dt>Network</dt>
            <dd>{{ { current: 'As it is now', changed: 'Changed since', unknown: 'Not compared' }[run.network_state] }}
              @if (run.input_revision) { <code [title]="run.input_revision">{{ run.input_revision.slice(0, 12) }}</code> }</dd>
            <dt>Solver</dt>
            <dd [title]="run.engine_version ?? ''">OpenDSS {{ solver() }}@if (run.service_version) {, Gridwright Study {{ run.service_version }}}</dd>
            <dt>Findings</dt><dd>{{ run.findings ?? 0 }}</dd>
            <dt>Assumptions</dt><dd data-testid="study-assumptions">{{ assumed() }}</dd>
            <dt>Run ID</dt><dd><code>{{ run.study_id }}</code></dd>
            @if (run.rerun_of) {
              <dt>Repeats</dt><dd><button type="button" class="sl-link" (click)="open(run.rerun_of)"><code>{{ run.rerun_of }}</code></button></dd>
            }
          </dl>
        </details>
        <details data-testid="study-runs" (toggle)="listing.set($any($event.target).open)">
          <summary>Runs of this feeder</summary>
          @if (runs(); as rows) {
            <ul>
              @for (r of rows; track r.study_id) {
                <li><button type="button" class="sl-link" [class.on]="r.study_id === run.study_id" [attr.data-testid]="'study-run-' + r.study_id"
                  (click)="open(r.study_id)">{{ r.created | date: 'd MMM y, HH:mm' }} · {{ title(r) }}
                  @if (r.network_state === 'current') { <span class="sl-now">network as it is now</span> }</button></li>
              } @empty { <li>None yet.</li> }
            </ul>
          } @else { <p>{{ failed() ? 'The list could not be loaded.' : 'Loading…' }}</p> }
        </details>
      </div>
    }
  `,
})
export class StudyLegendComponent {
  protected readonly store = inject(WorkspaceStore);
  private readonly api = inject(ApiService);
  protected readonly listing = signal(false);
  protected readonly runs = signal<StudyRun[] | null>(null);
  protected readonly failed = signal(false);

  protected readonly gradient = computed(() => {
    const stops = this.store.studyOverlay()?.legend.stops ?? [];
    if (stops.length < 2) return 'transparent';
    const lo = stops[0][0];
    const span = stops[stops.length - 1][0] - lo || 1;
    return `linear-gradient(to right, ${stops.map(([v, c]) => `${c} ${(((v - lo) / span) * 100).toFixed(1)}%`).join(', ')})`;
  });
  protected readonly closeText = computed(() =>
    this.store.study.earlier() && this.store.study.current() ? 'Back to the current result' : 'Remove the study colours');
  /** "DSS C-API Library version 0.14.5 revision …" in the result: its number. */
  protected readonly solver = computed(() => {
    const text = this.store.study.shown()?.run.engine_version ?? '';
    return /version (\S+)/.exec(text)?.[1] ?? text;
  });
  protected readonly assumed = computed(() => {
    const all = this.store.study.shown()?.run.assumptions ?? [];
    if (!all.length) return 'None';
    const fields = [...new Set(all.map((a) => a.field.replaceAll('_', ' ')))];
    return `${all.length}: ${fields.slice(0, 6).join(', ')}${fields.length > 6 ? ` and ${fields.length - 6} more` : ''}`;
  });
  /** What the list of runs is of; a new run or another feeder loads it again. */
  private readonly wanted = computed(() => {
    const current = this.store.study.current()?.run.study_id ?? '';
    return this.listing() && this.store.study.shown() ? `${this.store.activeFeeder()}|${current}` : null;
  });

  constructor() {
    effect((onCleanup) => {
      const wanted = this.wanted();
      this.runs.set(null);
      this.failed.set(false);
      if (!wanted) return;
      const asked = this.api.studies(wanted.split('|')[0]).subscribe({ next: (r) => this.runs.set(r), error: () => this.failed.set(true) });
      onCleanup(() => asked.unsubscribe());
    });
  }

  protected title(run: StudyRun): string {
    return run.study_types.map(kind).join(', ') + (run.scenario_name ? ` · ${run.scenario_name}` : '');
  }

  protected overlayLabel(name: string): string {
    return OVERLAYS[name] ?? name;
  }

  protected open(study: string): void {
    void this.store.showStudyOverlay(study, null, null, this.store.activeFeeder() ?? undefined);
  }
}
