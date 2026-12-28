// The panel under the answer to /usage: metrics of the AI calls, kept up to date while it is on screen.
//
// The backend writes only `UsagePanel(period)`; the figures come from GET /chat/usage (backend llm/usage.py). It asks
// every second while a call runs, every few seconds otherwise, and not at all when scrolled away or in a hidden tab.
import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, computed, effect, inject, input, signal, untracked } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { ApiService } from '../../core/api.service';
import { LlmCall, LlmCallDetail, LlmUsage, UsagePeriod } from '../../core/models';
import { prettyModel } from '../chat/composer/model-menu.component';

const RUNNING_MS = 1000;
const IDLE_MS = 4000;

const PERIODS: { id: UsagePeriod; label: string }[] = [
  { id: 'today', label: 'Today' },
  { id: '7d', label: '7 days' },
  { id: '30d', label: '30 days' },
  { id: 'all', label: 'All' },
];
const TABS = ['Overview', 'Calls', 'Models', 'Tools'] as const;
type Tab = (typeof TABS)[number];
const MEASURES = [
  { id: 'calls', label: 'Calls' },
  { id: 'total_tokens', label: 'Tokens' },
  { id: 'p50_ms', label: 'Answer time' },
] as const;
type Measure = (typeof MEASURES)[number]['id'];

const PURPOSES: Record<string, string> = {
  planner: 'Chat agents',
  fast: 'Quick tasks',
  vision: 'Drawings and photos',
  voice: 'Voice (sound)',
  voice_text: 'Voice (text)',
  voice_look: 'Voice (pictures)',
};
const PROVIDERS: Record<string, string> = { local: 'Local server', gemini: 'Gemini', openrouter: 'OpenRouter', huggingface: 'Hugging Face' };

/** 950 → "950", 61600 → "61.6k", 1712709 → "1.71M". */
export function compact(n: number): string {
  if (n >= 1e6) return `${(n / 1e6).toFixed(n >= 1e7 ? 1 : 2)}M`;
  if (n >= 1e4) return `${(n / 1e3).toFixed(n >= 1e5 ? 0 : 1)}k`;
  return Math.round(n).toLocaleString('en-IN');
}

export function duration(ms: number | null): string {
  if (ms === null) return '–';
  if (ms < 1000) return `${Math.round(ms)} ms`;
  return ms < 60_000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

@Component({
  selector: 'gp-ui-usage-panel',
  host: { style: 'display: block' }, // an inline host has no box, so the observer would never see it on screen
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="gp-card gp-usage" data-testid="usage-panel">
      <header>
        <h4>AI usage</h4>
        <span class="state" [class.off]="!!problem()"><i aria-hidden="true"></i>{{ problem() ? 'Not updating' : 'Live' }}</span>
        <div class="seg" role="group" aria-label="Period">
          @for (p of periods; track p.id) {
            <button type="button" [attr.aria-pressed]="period() === p.id" (click)="period.set(p.id)">{{ p.label }}</button>
          }
        </div>
      </header>
      @if (problem()) { <p class="gp-callout bad">{{ problem() }}</p> }

      @if (data(); as d) {
        <div class="now" data-testid="usage-now">
          @for (c of d.live.running; track c.id) {
            <div class="run">
              <span class="spin" aria-hidden="true"></span>
              <span class="what"><b>{{ model(c.model || c.purpose) }}</b> · {{ purpose(c.purpose) }}@if (c.question) { · {{ c.question }} }</span>
              <span class="num">{{ time(c.ms) }}</span>
            </div>
          } @empty {
            <span class="quiet">No call running</span>
          }
          <span class="quiet">Last minute: {{ d.live.calls_last_minute }} call{{ d.live.calls_last_minute === 1 ? '' : 's' }}, {{ short(d.live.tokens_last_minute) }} tokens</span>
        </div>

        <nav class="tabs" role="tablist" aria-label="Metrics">
          @for (t of tabs; track t) {
            <button type="button" role="tab" [attr.aria-selected]="tab() === t" (click)="tab.set(t)">{{ t }}</button>
          }
        </nav>

        <div class="body" [class.stale]="d.period !== period()">
          @switch (tab()) {
            @case ('Overview') {
              <dl class="gp-metrics">
                <div><dt>Calls</dt><dd>{{ short(d.totals.calls) }}</dd></div>
                <div><dt>Failed</dt><dd [class.bad]="d.totals.errors > 0">{{ d.totals.errors }}<small> {{ d.totals.error_pct }} %</small></dd></div>
                <div><dt>Typical answer</dt><dd>{{ time(d.totals.p50_ms) }}</dd></div>
                <div title="19 of 20 answers were faster"><dt>Slow (p95)</dt><dd>{{ time(d.totals.p95_ms) }}</dd></div>
                <div><dt>Tokens in</dt><dd>{{ short(d.totals.prompt_tokens) }}</dd></div>
                <div><dt>Tokens out</dt><dd>{{ short(d.totals.completion_tokens) }}</dd></div>
              </dl>

              @if (d.totals.calls) {
                <figure class="chart">
                  <figcaption>
                    <div class="seg" role="group" aria-label="Show in the chart">
                      @for (m of measures; track m.id) {
                        <button type="button" [attr.aria-pressed]="measure() === m.id" (click)="measure.set(m.id)">{{ m.label }}</button>
                      }
                    </div>
                    <span class="quiet">per {{ d.series.step }}</span>
                  </figcaption>
                  <div class="plot" (pointerleave)="hover.set(null)">
                    <span class="top">{{ chart().top }}</span>
                    <div class="cols" role="list" tabindex="0" [attr.aria-label]="chart().name + ' per ' + d.series.step + '; arrow keys move between the bars'"
                         (keydown.arrowleft)="step(-1, $event)" (keydown.arrowright)="step(1, $event)" (blur)="hover.set(null)">
                      @for (b of chart().bars; track b.at) {
                        <span class="col" role="listitem" [class.on]="hover() === $index" [attr.aria-label]="b.text" (pointerenter)="hover.set($index)">
                          @if (b.failed) { <i class="failed" [style.height.%]="b.failed"></i> }
                          @if (b.rest) { <i [style.height.%]="b.rest"></i> }
                        </span>
                      }
                    </div>
                    <div class="ends"><span>{{ chart().first }}</span><span>{{ chart().last }}</span></div>
                  </div>
                  <p class="readout" aria-live="polite">
                    @if (hovered(); as h) { {{ h }} } @else if (measure() === 'calls') {
                      <span class="key"><i></i>answered</span><span class="key"><i class="failed"></i>failed</span>
                    } @else { Point at a bar for its figures }
                  </p>
                </figure>
              }

              @if (d.errors.length) {
                <h5>Latest failures</h5>
                <ul class="gp-findings">
                  @for (e of d.errors; track $index) {
                    <li class="error"><code>{{ when(e.at) }}</code><span class="clip" [title]="e.error"><b>{{ model(e.model) }}</b>@if (e.count > 1) { ({{ e.count }} times) } {{ e.error || 'no reason given' }}</span></li>
                  }
                </ul>
              }
              <p class="gp-more">Since the app started ({{ when(d.live.started_at) }}): {{ d.live.calls }} calls, {{ short(d.live.tokens) }} tokens, {{ cost() }}.
                @if (d.source === 'memory') { There is no database, so older calls are not known. }
                @if (d.truncated) { Only the newest 50,000 calls are counted. }</p>
            }

            @case ('Calls') {
              <ul class="calls">
                @for (c of rows(); track c.call.id ?? $index) {
                  @if (c.question) { <li class="q" [title]="c.question">{{ c.question }}</li> }
                  <li [class]="c.call.status">
                    <button type="button" class="line" [disabled]="!c.call.id" [attr.aria-expanded]="c.call.id ? open() === c.call.id : null"
                            [title]="c.call.id ? '' : 'From before the app started: its text was not kept'" (click)="toggle(c.call.id!)">
                      <span class="mark" [title]="c.call.status"></span>
                      <span class="what"><b>{{ model(c.call.model) }}</b> · {{ purpose(c.call.purpose) }}</span>
                      <span class="num">{{ c.call.status === 'error' ? 'failed' : c.call.status === 'cancelled' ? 'stopped' : short(c.call.total_tokens) + ' tok' }}</span>
                      <span class="num">{{ time(c.call.ms) }}</span>
                      <span class="num at">{{ when(c.call.at) }}</span>
                    </button>
                    @if (c.call.id && open() === c.call.id) {
                      @if (detail(); as x) {
                        <div class="detail" data-testid="usage-call">
                          <p>{{ provider(x.provider) }} · {{ x.model }} · {{ x.prompt_tokens }} tokens in, {{ x.completion_tokens }} out
                            @if (x.first_token_ms !== null) { · first word after {{ time(x.first_token_ms) }} }
                            @if (x.cost !== null) { · {{ '$' + x.cost }} }
                            @if (x.finish_reason) { · ended: {{ x.finish_reason }} }</p>
                          @if (x.error) { <h6>Error</h6><pre class="err">{{ x.error }}</pre> }
                          @if (x.attempts.length) { <h6>Failed before the answer</h6><pre>{{ x.attempts.join('\\n') }}</pre> }
                          @if (x.reply) { <h6>Reply</h6><pre>{{ x.reply }}</pre> }
                          @for (t of x.tool_calls; track $index) { <h6>Asked for the tool {{ t.name }}</h6><pre>{{ t.arguments }}</pre> }
                          @if (x.reasoning) { <h6>Reasoning</h6><pre>{{ x.reasoning }}</pre> }
                          @for (m of x.messages; track $index) { <h6>Prompt: {{ m.role }}</h6><pre>{{ m.text }}</pre> }
                          @if (x.tools_offered.length) { <h6>Tools offered</h6><pre>{{ x.tools_offered.join(', ') }}</pre> }
                        </div>
                      } @else { <p class="gp-more">{{ detailProblem() || 'Loading…' }}</p> }
                    }
                  </li>
                } @empty { <li class="quiet">No calls in this period.</li> }
              </ul>
              <p class="gp-more">Click a call for its prompt and reply. The text of the latest 150 calls is kept in memory until the app stops; it is not stored or sent anywhere.</p>
            }

            @case ('Models') {
              <div class="gp-table"><table>
                <thead><tr><th>Model</th><th>Calls</th><th>Failed</th><th>Tokens</th><th>Typical</th><th>p95</th></tr></thead>
                <tbody>
                  @for (m of d.models; track m.model) {
                    <tr><td [title]="m.model">{{ model(m.model) }}</td><td class="num">{{ m.calls }}</td><td class="num" [class.bad]="m.errors">{{ m.errors }}</td>
                      <td class="num">{{ short(m.total_tokens) }}</td><td class="num">{{ time(m.p50_ms) }}</td><td class="num">{{ time(m.p95_ms) }}</td></tr>
                  } @empty { <tr><td colspan="6">No calls in this period.</td></tr> }
                </tbody>
              </table></div>
              @if (d.purposes.length) {
                <h5>What they were for</h5>
                <div class="gp-table"><table>
                  <thead><tr><th>Purpose</th><th>Calls</th><th>Failed</th><th>Tokens</th><th>Typical</th><th>p95</th></tr></thead>
                  <tbody>
                    @for (m of d.purposes; track m.purpose) {
                      <tr><td>{{ purpose(m.purpose) }}</td><td class="num">{{ m.calls }}</td><td class="num" [class.bad]="m.errors">{{ m.errors }}</td>
                        <td class="num">{{ short(m.total_tokens) }}</td><td class="num">{{ time(m.p50_ms) }}</td><td class="num">{{ time(m.p95_ms) }}</td></tr>
                    }
                  </tbody>
                </table></div>
              }
              @if (d.keys.length) {
                <h5>API keys, since the app started</h5>
                <div class="gp-table"><table>
                  <thead><tr><th>Key</th><th>Calls</th><th>Free today</th><th>State</th></tr></thead>
                  <tbody>
                    @for (k of d.keys; track $index) {
                      <tr><td>{{ provider(k.provider) }} {{ k.key }}</td><td class="num">{{ k.requests }}</td>
                        <td class="num">{{ k.free_today === undefined ? '–' : k.free_today + (k.free_limit_day ? ' of ' + k.free_limit_day : '') }}</td>
                        <td>{{ k.free_used_up ? 'free limit reached' : k.cooling_down_s ? 'waiting ' + k.cooling_down_s + ' s' : 'ready' }}</td></tr>
                    }
                  </tbody>
                </table></div>
              }
            }

            @case ('Tools') {
              <div class="gp-table"><table>
                <thead><tr><th>Tool</th><th>Runs</th><th>Failed</th><th>Typical</th><th>Longest</th></tr></thead>
                <tbody>
                  @for (t of d.tools; track t.tool) {
                    <tr><td><code>{{ t.tool }}</code></td><td class="num">{{ t.calls }}</td><td class="num" [class.bad]="t.errors">{{ t.errors }}</td>
                      <td class="num">{{ time(t.p50_ms) }}</td><td class="num">{{ time(t.max_ms) }}</td></tr>
                  } @empty { <tr><td colspan="5">No tool has run yet.</td></tr> }
                </tbody>
              </table></div>
              <p class="gp-more">Since the app started ({{ when(d.live.started_at) }}), the latest 500 runs, whatever the period.</p>
            }
          }
        </div>
      } @else if (!problem()) { <p class="gp-more">Loading…</p> }
    </section>
  `,
})
export class UsagePanelComponent {
  readonly props = input<{ period?: UsagePeriod } | null>(null);
  readonly renderNode = input<unknown>(null);
  readonly statementId = input<string | undefined>(undefined);

  private readonly api = inject(ApiService);
  protected readonly periods = PERIODS;
  protected readonly tabs = TABS;
  protected readonly measures = MEASURES;
  protected readonly period = signal<UsagePeriod>('7d');
  protected readonly tab = signal<Tab>('Overview');
  protected readonly measure = signal<Measure>('calls');
  protected readonly hover = signal<number | null>(null);
  protected readonly data = signal<LlmUsage | null>(null);
  protected readonly problem = signal('');
  protected readonly open = signal<string | null>(null);
  protected readonly detail = signal<LlmCallDetail | null>(null);
  protected readonly detailProblem = signal('');

  private timer: ReturnType<typeof setTimeout> | undefined;
  private onScreen = true;
  private gone = false;
  private asked = 0; // number of the newest request: a slower, older answer is dropped

  protected readonly short = compact;
  protected readonly time = duration;
  protected readonly model = (id: string): string => prettyModel(id).name;
  protected readonly purpose = (role: string): string => PURPOSES[role] ?? role;
  protected readonly provider = (name: string): string => PROVIDERS[name] ?? name;

  /** The calls, newest first; a turn's question stands once above its calls. */
  protected readonly rows = computed(() => {
    let last: string | null = null;
    return (this.data()?.calls ?? []).map((call: LlmCall) => {
      const question = call.turn && call.turn !== last ? call.question : null;
      last = call.turn;
      return { call, question };
    });
  });

  protected readonly cost = computed(() => {
    const cost = this.data()?.live.cost;
    return cost === null || cost === undefined ? 'cost not reported' : `cost $${cost ? cost.toFixed(4) : 0}`;
  });

  protected readonly chart = computed(() => {
    const { step, points } = this.data()?.series ?? { step: 'day' as const, points: [] };
    const measure = this.measure();
    const value = (p: (typeof points)[number]) => p[measure] ?? 0;
    const max = Math.max(1, ...points.map(value));
    const format = measure === 'p50_ms' ? duration : compact;
    const label = (at: number) => {
      const d = new Date(at * 1000);
      return step === 'hour'
        ? d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false })
        : d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short' });
    };
    return {
      name: MEASURES.find((m) => m.id === measure)!.label,
      top: format(max),
      first: points.length ? label(points[0].at) : '',
      last: points.length > 1 ? label(points[points.length - 1].at) : '',
      bars: points.map((p) => {
        const failed = measure === 'calls' ? p.errors : 0;
        const figures = p.calls
          ? `${p.calls} call${p.calls === 1 ? '' : 's'}${p.errors ? `, ${p.errors} failed` : ''}, ${compact(p.total_tokens)} tokens, typical answer ${duration(p.p50_ms)}`
          : 'no calls';
        return {
          at: p.at,
          failed: (100 * failed) / max,
          rest: (100 * (value(p) - failed)) / max,
          text: `${step === 'week' ? 'Week of ' : ''}${label(p.at)}: ${figures}`,
        };
      }),
    };
  });
  protected readonly hovered = computed(() => {
    const i = this.hover();
    return i === null ? null : (this.chart().bars[i]?.text ?? null);
  });

  constructor() {
    effect(() => {
      const period = this.props()?.period;
      if (period) this.period.set(period);
    });
    effect(() => {
      this.period();
      untracked(() => {
        this.hover.set(null);
        void this.load();
      });
    });

    const wake = () => this.visible() && void this.load();
    document.addEventListener('visibilitychange', wake);
    let observer: IntersectionObserver | undefined;
    if (typeof IntersectionObserver !== 'undefined') {
      observer = new IntersectionObserver((entries) => {
        const shown = entries[entries.length - 1].isIntersecting;
        const back = shown && !this.onScreen;
        this.onScreen = shown;
        if (back) wake();
      });
      observer.observe(inject<ElementRef<HTMLElement>>(ElementRef).nativeElement);
    }
    inject(DestroyRef).onDestroy(() => {
      this.gone = true;
      clearTimeout(this.timer);
      observer?.disconnect();
      document.removeEventListener('visibilitychange', wake);
    });
  }

  private visible(): boolean {
    return this.onScreen && !document.hidden;
  }

  private async load(): Promise<void> {
    clearTimeout(this.timer);
    const request = ++this.asked;
    try {
      const data = await firstValueFrom(this.api.llmUsage(this.period()));
      if (this.gone || request !== this.asked) return;
      this.data.set(data);
      this.problem.set('');
    } catch (err: any) {
      if (this.gone || request !== this.asked) return;
      this.problem.set(err?.error?.detail ?? 'The figures could not be read. Is the app still running?');
    }
    if (this.visible()) this.timer = setTimeout(() => void this.load(), this.data()?.live.running.length && !this.problem() ? RUNNING_MS : IDLE_MS);
  }

  protected async toggle(id: string): Promise<void> {
    const opening = this.open() !== id;
    this.open.set(opening ? id : null);
    this.detail.set(null);
    this.detailProblem.set('');
    if (!opening) return;
    try {
      const detail = await firstValueFrom(this.api.llmCall(id));
      if (this.open() === id) this.detail.set(detail);
    } catch (err: any) {
      if (this.open() === id) this.detailProblem.set(err?.error?.detail ?? 'The call could not be read');
    }
  }

  /** The next bar with the arrow keys, from the newest one. */
  protected step(by: number, event: Event): void {
    event.preventDefault();
    const last = this.chart().bars.length - 1;
    const from = this.hover();
    this.hover.set(from === null ? last : Math.min(last, Math.max(0, from + by)));
  }

  /** "14:05" for today, else "27 Dec, 14:05". */
  protected when(at: number): string {
    const d = new Date(at * 1000);
    const time = d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false });
    return d.toDateString() === new Date().toDateString() ? time : `${d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })}, ${time}`;
  }
}
