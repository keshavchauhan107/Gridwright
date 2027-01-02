// OpenUI component library rendered inside assistant chat messages.
//
// The renderer instantiates these components dynamically and sets three inputs: `props` (parsed
// arguments), `renderNode` and `statementId`. Child element nodes are rendered with <openui-render-node>.
// Buttons call the OpenUI triggerAction; the chat panel turns those events into chat turns or map moves.
import { ChangeDetectionStrategy, Component, Directive, computed, inject, input, linkedSignal, signal } from '@angular/core';
import {
  OpenUiRenderNodeComponent,
  createLibrary,
  defineComponent,
  injectOpenUiContext,
  injectTriggerAction,
} from '@openuidev/angular-lang';
import { firstValueFrom } from 'rxjs';
import * as z from 'zod';

import { ApiService } from '../../core/api.service';

import { CHAT_COMPONENTS } from './chat-library';
import { CHAT_SCHEMAS, ChatComponentName, ComponentName, SCHEMAS, findingSchema, metricSchema } from './schema';

/** Action type the chat panel handles by focusing a feeder on the map. */
export const FOCUS_FEEDER = 'focus_feeder';

type Props<N extends ComponentName> = z.infer<(typeof SCHEMAS)[N]['props']>;

/** Inputs every OpenUI component receives. */
@Directive()
abstract class GenUiBase<N extends ComponentName> {
  readonly props = input<Props<N> | null>(null);
  readonly renderNode = input<unknown>(null);
  readonly statementId = input<string | undefined>(undefined);
}

@Component({
  selector: 'gp-ui-stack',
  imports: [OpenUiRenderNodeComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<div class="gp-stack"><openui-render-node [value]="props()?.children" [library]="ctx.library" [context]="ctx" /></div>`,
})
export class StackComponent extends GenUiBase<'Stack'> {
  protected readonly ctx = injectOpenUiContext();
}

@Component({
  selector: 'gp-ui-card',
  imports: [OpenUiRenderNodeComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="gp-card">
      <header>
        <h4>{{ props()?.title }}</h4>
        @if (props()?.subtitle) { <span>{{ props()?.subtitle }}</span> }
      </header>
      <div class="gp-stack"><openui-render-node [value]="props()?.children" [library]="ctx.library" [context]="ctx" /></div>
    </section>
  `,
})
export class CardComponent extends GenUiBase<'Card'> {
  protected readonly ctx = injectOpenUiContext();
}

@Component({
  selector: 'gp-ui-metrics',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <dl class="gp-metrics">
      @for (m of items(); track $index) {
        <div>
          <dt>{{ m.label }}</dt>
          <dd [class]="m.tone ?? ''">{{ format(m.value) }}@if (m.unit) {<small> {{ m.unit }}</small>}</dd>
        </div>
      }
    </dl>
  `,
})
export class MetricsComponent extends GenUiBase<'Metrics'> {
  protected readonly items = computed<z.infer<typeof metricSchema>[]>(() => this.props()?.items ?? []);
  protected format(value: string | number): string {
    return typeof value === 'number' ? value.toLocaleString('en-IN', { maximumFractionDigits: 3 }) : value;
  }
}

@Component({
  selector: 'gp-ui-table',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="gp-table">
      <table>
        <thead><tr>@for (c of props()?.columns ?? []; track $index) { <th>{{ c }}</th> }</tr></thead>
        <tbody>
          @for (row of props()?.rows ?? []; track $index) {
            <tr>
              @for (cell of row; track $index; let i = $index) {
                <td [class.num]="isNumber(cell)">
                  @if (i === props()?.feederColumn) {
                    <button type="button" class="gp-link" (click)="focus(cell)">{{ cell }}</button>
                  } @else {
                    {{ cell }}
                  }
                </td>
              }
            </tr>
          }
        </tbody>
      </table>
    </div>
  `,
})
export class TableComponent extends GenUiBase<'Table'> {
  private readonly trigger = injectTriggerAction();
  protected isNumber(cell: unknown): boolean {
    return typeof cell === 'number';
  }
  protected focus(feeder: string | number): void {
    void this.trigger(`Show feeder ${feeder}`, undefined, { type: FOCUS_FEEDER, params: { feeder: String(feeder) } });
  }
}

@Component({
  selector: 'gp-ui-findings',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <ul class="gp-findings" [class.all]="all()">
      @for (f of items(); track $index) {
        <li [class]="f.severity">
          <code>{{ f.rule }}</code>
          <span>{{ f.message }}</span>
          @if (f.fixable) { <em>auto-fix</em> }
        </li>
      } @empty {
        <li class="ok"><span>No findings.</span></li>
      }
    </ul>
    @if (all()) {
      <p class="gp-more">All {{ all()!.length }} findings, validated just now ·
        <button type="button" class="gp-link" (click)="all.set(null)">Show fewer</button></p>
    } @else if (props()?.more) {
      @if (props()?.feeder) {
        <p class="gp-more">
          <button type="button" class="gp-link" [disabled]="loading()" (click)="loadAll()">
            {{ loading() ? 'Loading…' : 'Show ' + props()?.more + ' more' }}</button>
          @if (error()) { <span class="err"> · {{ error() }}</span> }
        </p>
      } @else {
        <p class="gp-more">and {{ props()?.more }} more in the review panel</p>
      }
    }
  `,
})
export class FindingsComponent extends GenUiBase<'Findings'> {
  private readonly api = inject(ApiService);
  /** The feeder's full, current list once "Show N more" was clicked (the card holds the first few only). */
  protected readonly all = signal<z.infer<typeof findingSchema>[] | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal('');
  protected readonly items = computed<z.infer<typeof findingSchema>[]>(() => this.all() ?? this.props()?.items ?? []);

  protected async loadAll(): Promise<void> {
    const feeder = this.props()?.feeder;
    if (!feeder || this.loading()) return;
    this.loading.set(true);
    this.error.set('');
    try {
      const report = await firstValueFrom(this.api.validate(feeder));
      const rank = { error: 0, warning: 1, info: 2 } as const;
      this.all.set(
        report.findings
          .map((f) => ({ rule: f.rule_id, severity: f.severity, message: f.message, fixable: !!f.fix || undefined }))
          .sort((a, b) => rank[a.severity] - rank[b.severity]),
      );
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? 'Could not load the findings');
    } finally {
      this.loading.set(false);
    }
  }
}

@Component({
  selector: 'gp-ui-bar-chart',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <figure class="gp-bars">
      <figcaption>{{ props()?.title }}</figcaption>
      @for (bar of bars(); track $index) {
        <div class="bar">
          <span class="label" [title]="bar.label">{{ bar.label }}</span>
          <span class="track">
            <span class="fill" [class.over]="bar.over" [style.width.%]="bar.pct"></span>
            @if (limitPct() !== null) { <span class="limit" [style.left.%]="limitPct()"></span> }
          </span>
          <span class="value">{{ bar.value }}{{ props()?.unit ? ' ' + props()?.unit : '' }}</span>
        </div>
      }
    </figure>
  `,
})
export class BarChartComponent extends GenUiBase<'BarChart'> {
  private readonly scaleMax = computed(() => {
    const p = this.props();
    return Math.max(...(p?.values ?? [0]), p?.limit ?? 0, 1e-9);
  });
  protected readonly limitPct = computed(() => {
    const limit = this.props()?.limit;
    return limit === undefined ? null : (limit / this.scaleMax()) * 100;
  });
  protected readonly bars = computed(() => {
    const p = this.props();
    const limit = p?.limit;
    return (p?.labels ?? []).map((label, i) => {
      const value = p?.values[i] ?? 0;
      return { label, value, pct: (value / this.scaleMax()) * 100, over: limit !== undefined && value > limit };
    });
  });
}

const LINE_COLORS = ['#868e96', '#1c7ed6', '#7048e8', '#2f9e44', '#e8590c'];

@Component({
  selector: 'gp-ui-line-chart',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <figure class="gp-lines">
      <figcaption>{{ props()?.title }}</figcaption>
      <svg viewBox="0 0 340 150" role="img" [attr.aria-label]="props()?.title">
        <line class="axis" x1="34" y1="10" x2="34" y2="126" /><line class="axis" x1="34" y1="126" x2="306" y2="126" />
        <text class="tick" x="30" y="14" text-anchor="end">{{ fmt(left().max) }}</text>
        <text class="tick" x="30" y="128" text-anchor="end">{{ fmt(left().min) }}</text>
        @if (props()?.unit) { <text class="tick" x="2" y="72">{{ props()?.unit }}</text> }
        @if (hasRight()) {
          <line class="axis" x1="306" y1="10" x2="306" y2="126" />
          <text class="tick" x="310" y="14">{{ fmt(right().max) }}</text>
          <text class="tick" x="310" y="128">{{ fmt(right().min) }}</text>
          @if (props()?.unit2) { <text class="tick" x="310" y="72">{{ props()?.unit2 }}</text> }
        }
        @for (t of xTicks(); track t.i) { <text class="tick" [attr.x]="t.x" y="140" text-anchor="middle">{{ t.label }}</text> }
        @for (s of lines(); track s.name) {
          <polyline [attr.points]="s.points" [attr.stroke]="s.color" [class.dashed]="s.right" fill="none" />
        }
      </svg>
      <div class="keys">
        @for (s of lines(); track s.name) { <span><i [style.background]="s.color"></i>{{ s.name }}</span> }
      </div>
    </figure>
  `,
})
export class LineChartComponent extends GenUiBase<'LineChart'> {
  private range(right: boolean): { min: number; max: number } {
    const vals = (this.props()?.series ?? []).filter((s) => (s.axis === 'right') === right).flatMap((s) => s.values);
    if (!vals.length) return { min: 0, max: 1 };
    let min = Math.min(...vals), max = Math.max(...vals);
    if (min > 0 && min < max * 0.5) min = 0;
    if (max === min) max = min + 1;
    return { min, max };
  }
  protected readonly left = computed(() => this.range(false));
  protected readonly right = computed(() => this.range(true));
  protected readonly hasRight = computed(() => (this.props()?.series ?? []).some((s) => s.axis === 'right'));
  private readonly count = computed(() => Math.max(1, ...(this.props()?.series ?? []).map((s) => s.values.length)));
  private x(i: number): number {
    return 34 + (272 * i) / Math.max(1, this.count() - 1);
  }
  protected readonly lines = computed(() =>
    (this.props()?.series ?? []).map((s, k) => {
      const right = s.axis === 'right';
      const r = right ? this.right() : this.left();
      const points = s.values.map((v, i) => `${this.x(i).toFixed(1)},${(126 - ((v - r.min) / (r.max - r.min)) * 116).toFixed(1)}`).join(' ');
      return { name: s.name, color: LINE_COLORS[k % LINE_COLORS.length], points, right };
    }),
  );
  protected readonly xTicks = computed(() => {
    const labels = this.props()?.labels ?? [];
    const step = Math.max(1, Math.ceil(labels.length / 6));
    return labels.map((label, i) => ({ i, label, x: this.x(i) })).filter((t) => t.i % step === 0);
  });
  protected fmt(v: number): string {
    if (v === 0) return '0';
    return Math.abs(v) >= 100 ? Math.round(v).toString() : v.toFixed(Math.abs(v) >= 10 ? 0 : 2);
  }
}

@Component({
  selector: 'gp-ui-callout',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<p class="gp-callout" [class]="props()?.tone ?? 'info'">{{ props()?.text }}</p>`,
})
export class CalloutComponent extends GenUiBase<'Callout'> {}

@Component({
  selector: 'gp-ui-sources',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (items().length) {
      <details class="gp-sources">
        <summary>
          <svg class="chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>
          <span class="head">{{ items().length }} web source{{ items().length > 1 ? 's' : '' }}</span>
          <span class="sites">{{ sites() }}</span>
        </summary>
        @if (props()?.label) { <div class="label">{{ props()?.label }}</div> }
        <ol>
          @for (s of items(); track $index) {
            <li>
              <a [href]="s.url" target="_blank" rel="noopener noreferrer nofollow" [title]="s.url">{{ s.name }}</a>
              <span class="site">{{ s.site }}@if (s.published) { · {{ s.published }} }</span>
              @if (s.excerpt) { <p>{{ s.excerpt }}</p> }
            </li>
          }
        </ol>
      </details>
    }
  `,
})
export class SourcesComponent extends GenUiBase<'Sources'> {
  /** Only http(s) links are shown: a model-written program must not produce javascript: or data: links. */
  protected readonly items = computed(() =>
    (this.props()?.items ?? []).flatMap((s) => {
      try {
        const url = new URL(s.url);
        if (url.protocol !== 'https:' && url.protocol !== 'http:') return [];
        const site = url.hostname.replace(/^www\./, '');
        return [{ ...s, url: url.href, site, name: sourceName(s.title, url) }];
      } catch {
        return [];
      }
    }),
  );
  /** The collapsed line: the distinct sites, e.g. "uhbvn.org.in · scribd.com · +2". */
  protected readonly sites = computed(() => {
    const sites = [...new Set(this.items().map((s) => s.site))];
    return sites.slice(0, 3).join(' · ') + (sites.length > 3 ? ` · +${sites.length - 3}` : '');
  });
}

/** A readable name: the page title, or for an untitled document (a PDF whose title is its URL) the file name. */
function sourceName(title: string, url: URL): string {
  const t = title?.trim();
  if (t && !/^https?:\/\//i.test(t)) return t;
  const file = decodeURIComponent(url.pathname.split('/').filter(Boolean).pop() ?? '');
  return file || url.hostname.replace(/^www\./, '');
}

@Component({
  selector: 'gp-ui-actions',
  imports: [OpenUiRenderNodeComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<div class="gp-actions"><openui-render-node [value]="props()?.buttons" [library]="ctx.library" [context]="ctx" /></div>`,
})
export class ActionsComponent extends GenUiBase<'Actions'> {
  protected readonly ctx = injectOpenUiContext();
}

@Component({
  selector: 'gp-ui-button',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<button type="button" class="gp-btn" [class.primary]="props()?.variant === 'primary'" (click)="send()">{{ props()?.label }}</button>`,
})
export class ButtonComponent extends GenUiBase<'Button'> {
  private readonly trigger = injectTriggerAction();
  protected send(): void {
    const p = this.props();
    if (p?.message) void this.trigger(p.message);
  }
}

@Component({
  selector: 'gp-ui-map-button',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<button type="button" class="gp-btn map" (click)="show()">{{ props()?.label }}</button>`,
})
export class MapButtonComponent extends GenUiBase<'MapButton'> {
  private readonly trigger = injectTriggerAction();
  protected show(): void {
    const p = this.props();
    if (p?.feeder) void this.trigger(p.label, undefined, {
      type: FOCUS_FEEDER, params: { feeder: p.feeder, view: p.view, element: p.element },
    });
  }
}

@Component({
  selector: 'gp-ui-feeder-form',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <form class="gp-form" (submit)="$event.preventDefault(); submit()">
      <label>Substation<input [value]="substation()" (input)="substation.set(value($event))" placeholder="e.g. RIVERSIDE GRID" required /></label>
      <label>Destination<input [value]="destination()" (input)="destination.set(value($event))" placeholder="Locality (optional for schematic)" /></label>
      <div class="pair">
        <label>DTs<input type="number" min="1" max="500" [value]="dts()" (input)="dts.set(+value($event))" /></label>
        <label>Phase
          <select (change)="phase.set(value($event))">
            <option value="single-phase" [selected]="phase() === 'single-phase'">Single (25 kVA)</option>
            <option value="three-phase" [selected]="phase() === 'three-phase'">Three</option>
          </select>
        </label>
        <label>RMUs<input type="number" min="0" max="20" [value]="rmus()" (input)="rmus.set(+value($event))" /></label>
      </div>
      <label class="check"><input type="checkbox" [checked]="schematic()" (change)="schematic.set(checked($event))" /> Connectivity only (no map route)</label>
      <button type="submit" class="gp-btn primary" [disabled]="!substation().trim() || (!schematic() && !destination().trim())">Plan feeder</button>
    </form>
  `,
})
export class FeederFormComponent extends GenUiBase<'FeederForm'> {
  private readonly trigger = injectTriggerAction();
  // Prefilled from the model's arguments; the user's edits stand until the arguments change.
  protected readonly substation = linkedSignal(() => this.props()?.substation ?? '');
  protected readonly destination = linkedSignal(() => this.props()?.destination ?? '');
  protected readonly dts = signal(20);
  protected readonly phase = signal('single-phase');
  protected readonly rmus = signal(2);
  protected readonly schematic = signal(false);

  protected value(e: Event): string {
    return (e.target as HTMLInputElement).value;
  }
  protected checked(e: Event): boolean {
    return (e.target as HTMLInputElement).checked;
  }

  protected submit(): void {
    const parts = [this.schematic() ? 'Create a connectivity-only feeder' : 'Create a feeder', `from ${this.substation().trim()}`];
    if (this.destination().trim()) parts.push(`to ${this.destination().trim()}`);
    parts.push(`with ${this.dts()} ${this.phase()} DTs`);
    if (this.rmus() > 0) parts.push(`and ${this.rmus()} RMUs`);
    void this.trigger(parts.join(' '));
  }
}

const COMPONENTS: Record<ComponentName, unknown> = {
  Stack: StackComponent,
  Card: CardComponent,
  Metrics: MetricsComponent,
  Table: TableComponent,
  Findings: FindingsComponent,
  BarChart: BarChartComponent,
  LineChart: LineChartComponent,
  Callout: CalloutComponent,
  Sources: SourcesComponent,
  Actions: ActionsComponent,
  Button: ButtonComponent,
  MapButton: MapButtonComponent,
  FeederForm: FeederFormComponent,
};

/** The cards (SCHEMAS, offered to the LLM) and the chat shell (CHAT_SCHEMAS, built in the browser) together. */
export const gridLibrary = createLibrary({
  root: 'Stack',
  components: [
    ...(Object.keys(SCHEMAS) as ComponentName[]).map((name) =>
      defineComponent({
        name,
        description: SCHEMAS[name].description,
        props: SCHEMAS[name].props,
        component: COMPONENTS[name] as never,
      }),
    ),
    ...(Object.keys(CHAT_SCHEMAS) as ChatComponentName[]).map((name) =>
      defineComponent({
        name,
        description: CHAT_SCHEMAS[name].description,
        props: CHAT_SCHEMAS[name].props,
        component: CHAT_COMPONENTS[name] as never,
      }),
    ),
  ],
});
