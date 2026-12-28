import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of, throwError } from 'rxjs';

import { ApiService } from '../../core/api.service';
import { LlmCall, LlmUsage, UsageFigures, UsagePeriod } from '../../core/models';
import { UsagePanelComponent, compact, duration } from './usage-panel.component';

const at = Date.now() / 1000;
const figures: UsageFigures = {
  calls: 402, errors: 28, error_pct: 7, prompt_tokens: 1_700_000, completion_tokens: 12_709, total_tokens: 1_712_709,
  avg_ms: 3000, p50_ms: 2400, p95_ms: 37_000, max_ms: 90_000,
};
const call = (id: string | null, more: Partial<LlmCall> = {}): LlmCall => ({
  id, at, model: 'vendor/small-model:free', provider: 'openrouter', purpose: 'planner', status: 'ok', ms: 1200, first_token_ms: null,
  prompt_tokens: 900, completion_tokens: 100, total_tokens: 1000, cost: 0, error: null, question: 'Validate it', turn: 't1', ...more,
});
const usage = (period: UsagePeriod, running: LlmCall[] = []): LlmUsage => ({
  period, source: 'database', truncated: false, now: at,
  live: { running, calls_last_minute: 1, tokens_last_minute: 1000, started_at: at, calls: 8, errors: 0, tokens: 61_600, cost: 0 },
  totals: figures,
  series: { step: 'day', points: [{ at: at - 86_400, calls: 4, errors: 1, total_tokens: 900, p50_ms: 800 }, { at, calls: 0, errors: 0, total_tokens: 0, p50_ms: null }] },
  models: [{ ...figures, model: 'vendor/small-model:free', last_at: at }], purposes: [], tools: [],
  errors: [{ at, model: 'vendor/small-model:free', error: 'HTTP 402', count: 3 }],
  calls: [call('c2'), call('c1'), call(null, { turn: null, question: null })], keys: [],
});

describe('UsagePanelComponent', () => {
  let fixture: ComponentFixture<UsagePanelComponent>;
  let asked: UsagePeriod[];
  let answer: (period: UsagePeriod) => ReturnType<ApiService['llmUsage']>;

  beforeEach(() => {
    vi.useFakeTimers();
    asked = [];
    answer = (period) => of(usage(period));
    const llmUsage: ApiService['llmUsage'] = (period) => {
      asked.push(period);
      return answer(period);
    };
    const llmCall: ApiService['llmCall'] = (id) => of({
      ...call(id), messages: [{ role: 'user', text: 'Is <b>F1</b> valid?' }], tools_offered: [], reply: 'Yes', reasoning: '', tool_calls: [],
      finish_reason: 'stop', attempts: [],
    });
    TestBed.configureTestingModule({ providers: [{ provide: ApiService, useValue: { llmUsage, llmCall } }] });
  });
  afterEach(() => {
    fixture.destroy();
    vi.useRealTimers();
  });

  const settle = async (ms = 0) => {
    await vi.advanceTimersByTimeAsync(ms);
    fixture.detectChanges();
  };
  const start = async (period: UsagePeriod = '7d') => {
    fixture = TestBed.createComponent(UsagePanelComponent);
    fixture.componentRef.setInput('props', { period });
    fixture.detectChanges();
    await settle();
  };
  const text = () => (fixture.nativeElement as HTMLElement).textContent!.replace(/\s+/g, ' ');
  const press = async (label: string) => {
    const buttons = [...(fixture.nativeElement as HTMLElement).querySelectorAll('button')];
    buttons.find((b) => b.textContent!.trim().startsWith(label))!.click();
    await settle();
  };

  it('shows the figures of the period asked for and changes it', async () => {
    await start('today');
    expect(asked.at(-1)).toBe('today');
    expect(text()).toContain('Failed28 7 %');
    expect(text()).toContain('Tokens in1.70M');
    await press('30 days');
    expect(asked.at(-1)).toBe('30d');
  });

  it('asks faster while a call runs, and stops when it is gone', async () => {
    answer = (period) => of(usage(period, [call('c3', { status: 'running', ms: 700 })]));
    await start();
    expect(text()).toContain('700 ms');
    let n = asked.length;
    await settle(1000);
    expect(asked.length).toBe(n + 1);
    answer = (period) => of(usage(period));
    await settle(1000);
    expect(text()).toContain('No call running');
    n = asked.length;
    await settle(3000);
    expect(asked.length).toBe(n);
    fixture.destroy();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(asked.length).toBe(n);
  });

  it('does not ask in a hidden tab', async () => {
    await start();
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
    await settle(4000); // the request that was already planned
    const n = asked.length;
    await settle(20_000);
    expect(asked.length).toBe(n);
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event('visibilitychange'));
    expect(asked.length).toBe(n + 1);
    hidden.mockRestore();
  });

  it('opens a call with its prompt as plain text; a call of an earlier run cannot be opened', async () => {
    await start();
    await press('Calls'); // the tab comes before the chart's button of the same name
    const lines = [...(fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>('.calls .line')];
    expect(lines.map((l) => l.disabled)).toEqual([false, false, true]);
    expect(fixture.nativeElement.querySelectorAll('.calls .q').length).toBe(1); // one question for the turn's two calls
    lines[0].click();
    await settle();
    expect(fixture.nativeElement.querySelector('.detail').textContent).toContain('Is <b>F1</b> valid?');
  });

  it('keeps the last figures and says so when the app does not answer', async () => {
    await start();
    answer = () => throwError(() => new Error('down'));
    await settle(4000);
    expect(text()).toContain('Not updating');
    expect(text()).toContain('Tokens in1.70M');
  });

  it('writes short numbers and times', () => {
    expect([950, 61_600, 1_712_709].map(compact)).toEqual(['950', '61.6k', '1.71M']);
    expect([null, 950, 3877, 75_000].map(duration)).toEqual(['–', '950 ms', '3.9 s', '1 min 15 s']);
  });
});
