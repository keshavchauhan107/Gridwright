import { ChangeDetectionStrategy, Component, ElementRef, computed, inject, signal } from '@angular/core';

import { ChatService, labelFor } from '../../../core/chat.service';
import type { ChatStep } from '../../../core/models';

type State = 'idle' | 'running' | 'done' | 'error';

interface AgentNode {
  key: string;
  name: string;
  role: string;
  state: State;
  /** Tool calls this agent made in the turn. */
  calls: number;
  /** What it is doing now / did last. */
  last: string;
  x: number;
  y: number;
}

/** The specialists the supervisor can delegate to (backend `agents/prompts.py` SPECIALISTS). */
const SPECIALISTS: { key: string; name: string; role: string }[] = [
  { key: 'hierarchy', name: 'Hierarchy', role: 'Regions, sub-regions, substations' },
  { key: 'designer', name: 'Designer', role: 'Routes, feeders, equipment' },
  { key: 'validator', name: 'Validator', role: 'Rules, load flow, fixes' },
  { key: 'analyst', name: 'Analyst', role: 'Summaries, standards, comparisons' },
];

const W = 320;
const TOP_Y = 34;
const ROW_Y = 132;

/**
 * The composer's "agents" chip and its graph: the supervisor (or the built-in planner when no model is available)
 * above the four specialists it can hand work to. While a turn runs the agents at work pulse and their edges flow;
 * afterwards the graph shows who did what for the latest answer (tool calls per agent, the last step).
 */
@Component({
  selector: 'app-agent-graph',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(document:pointerdown)': 'outside($event)' },
  template: `
    <button type="button" class="chip" [class.open]="open()" [class.busy]="chat.streaming()" data-testid="agents-chip"
      [attr.aria-expanded]="open()" [title]="chipTip()" (click)="open.set(!open())">
      <span class="dot" [class.on]="active() > 0"></span>
      <span>{{ active() }} agent{{ active() === 1 ? '' : 's' }}</span>
    </button>
    @if (open()) {
      <div class="panel" role="dialog" aria-label="Agent graph" data-testid="agent-graph">
        <header>
          <strong>Agent graph</strong>
          <span>{{ chat.streaming() ? 'Working now' : steps().length ? 'Latest answer' : 'Ready' }}</span>
        </header>
        <svg [attr.viewBox]="'0 0 ' + W + ' 196'" class="graph">
          @for (n of specialists(); track n.key) {
            <path [attr.d]="edge(n)" class="edge" [class]="'edge ' + n.state" />
          }
          @for (n of all(); track n.key) {
            <g [attr.transform]="'translate(' + n.x + ',' + n.y + ')'" [class]="'node ' + n.state + (n.key === top().key ? ' top' : '')">
              <title>{{ n.name }} — {{ n.role }}{{ n.last ? ' · ' + n.last : '' }}</title>
              @if (n.state === 'running') { <circle r="25" class="halo" /> }
              <circle r="19" class="disc" />
              <text class="ini" dy="4">{{ n.name.slice(0, 2) }}</text>
              @if (n.calls) {
                <g transform="translate(14,-14)"><circle r="8" class="count" /><text dy="3.2" class="num">{{ n.calls }}</text></g>
              }
              <text class="nm" [attr.dy]="n.key === top().key ? -27 : 34">{{ n.name }}</text>
            </g>
          }
        </svg>
        <ul class="legend">
          @for (n of involved(); track n.key) {
            <li [class]="n.state"><span class="sw"></span><b>{{ n.name }}</b><span class="what">{{ n.last || n.role }}</span></li>
          } @empty {
            <li class="idle"><span class="what">Ask something: the supervisor plans the steps and hands parts to the specialists.</span></li>
          }
        </ul>
      </div>
    }
  `,
  styles: `
    :host { position: relative; display: inline-flex; }
    .chip { display: inline-flex; align-items: center; gap: 6px; height: 26px; padding: 0 10px; border: 1px solid var(--line, #e3e6ea); border-radius: 13px;
      background: var(--surface-2, #f6f7f9); color: #4a5361; font: inherit; font-size: 12px; cursor: pointer; white-space: nowrap; }
    .chip:hover, .chip.open { border-color: var(--brand-line); color: var(--text); }
    .dot { width: 7px; height: 7px; border-radius: 50%; background: #adb5bd; }
    .dot.on { background: var(--brand); }
    .chip.busy .dot { animation: blink 1s ease-in-out infinite; }
    @keyframes blink { 50% { opacity: .25; } }
    .panel { position: absolute; z-index: 40; left: 0; bottom: calc(100% + 8px); width: 340px; background: #fff; border: 1px solid var(--line, #e3e6ea);
      border-radius: 14px; box-shadow: 0 12px 32px rgba(20, 30, 40, .18); padding: 10px 10px 8px; animation: rise .14s ease-out; }
    @keyframes rise { from { opacity: 0; transform: translateY(6px); } }
    header { display: flex; align-items: baseline; justify-content: space-between; padding: 0 4px 4px; font-size: 13px; }
    header span { font-size: 11px; color: var(--muted); }
    .graph { width: 100%; height: auto; display: block; }
    .edge { fill: none; stroke: #d5dbe1; stroke-width: 1.6; }
    .edge.done { stroke: var(--brand); stroke-opacity: .55; }
    .edge.error { stroke: var(--danger); stroke-opacity: .6; }
    .edge.running { stroke: var(--brand); stroke-width: 2; stroke-dasharray: 5 5; animation: flow .6s linear infinite; }
    @keyframes flow { to { stroke-dashoffset: -10; } }
    .disc { fill: #f1f3f5; stroke: #cfd5dc; stroke-width: 1.5; }
    .node.top .disc { fill: #eef6ff; stroke: #93b4dd; }
    .node.done .disc { fill: var(--brand-soft, #e6f4ec); stroke: var(--brand); }
    .node.running .disc { fill: #fff; stroke: var(--brand); stroke-width: 2.4; }
    .node.error .disc { fill: #fdecec; stroke: var(--danger); }
    .halo { fill: var(--brand); opacity: .15; animation: pulse 1.2s ease-in-out infinite; transform-origin: center; }
    @keyframes pulse { 50% { opacity: .03; transform: scale(1.2); } }
    .ini { text-anchor: middle; font-size: 11.5px; font-weight: 700; fill: #4a5361; }
    .node.done .ini, .node.running .ini { fill: var(--brand-ink, #146c43); }
    .nm { text-anchor: middle; font-size: 11px; fill: #1f2a37; font-weight: 500; }
    .node.idle .nm { fill: #8a929c; }
    .count { fill: var(--brand); stroke: #fff; stroke-width: 1.5; }
    .node.error .count { fill: var(--danger); }
    .num { text-anchor: middle; font-size: 9px; font-weight: 700; fill: #fff; }
    .legend { list-style: none; margin: 4px 0 0; padding: 6px 4px 0; border-top: 1px solid #eef0f3; display: flex; flex-direction: column; gap: 4px;
      font-size: 11.5px; color: #4a5361; max-height: 120px; overflow-y: auto; }
    .legend li { display: flex; align-items: baseline; gap: 6px; min-width: 0; }
    .legend .sw { flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--brand); transform: translateY(-1px); }
    .legend li.running .sw { animation: blink 1s infinite; }
    .legend li.error .sw { background: var(--danger); }
    .legend .what { color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    @media (prefers-reduced-motion: reduce) { .edge.running, .halo, .chip.busy .dot, .legend li.running .sw, .panel { animation: none; } }
  `,
})
export class AgentGraphComponent {
  protected readonly chat = inject(ChatService);
  private readonly host = inject(ElementRef).nativeElement as HTMLElement;
  protected readonly W = W;
  protected readonly open = signal(false);

  /** The live steps while a turn runs, else the latest answer's. */
  protected readonly steps = computed<ChatStep[]>(() => {
    if (this.chat.streaming()) return this.chat.liveSteps();
    const last = [...this.chat.messages()].reverse().find((m) => m.role === 'assistant');
    return last?.steps ?? [];
  });
  private readonly planner = computed(() => this.steps().some((s) => s.agent === 'planner'));

  protected readonly top = computed<AgentNode>(() => {
    const planner = this.planner();
    const own = this.steps().filter((s) => !s.agent || s.agent === 'supervisor' || s.agent === 'planner');
    return {
      key: 'supervisor',
      name: planner ? 'Planner' : 'Supervisor',
      role: planner ? 'Built-in planner (rule-based, no AI model)' : 'Plans the steps, delegates, answers',
      ...status(own, this.chat.streaming() && !this.specialists().some((n) => n.state === 'running')),
      x: W / 2,
      y: TOP_Y + 12,
    };
  });

  protected readonly specialists = computed<AgentNode[]>(() => {
    const steps = this.steps();
    const gap = W / SPECIALISTS.length;
    return SPECIALISTS.map((a, i) => {
      const own = steps.filter((s) => s.agent === a.key);
      const asked = steps.filter((s) => s.tool === 'delegate' && (s.args?.['agent'] as string | undefined) === a.key);
      const st = status(own, false);
      const running = asked.some((s) => s.status === 'running') || own.some((s) => s.status === 'running');
      const state: State = running ? 'running' : asked.some((s) => s.status === 'error') ? 'error' : own.length || asked.length ? (st.state === 'idle' ? 'done' : st.state) : 'idle';
      const last = st.last || (asked.length ? (asked[asked.length - 1].summary ?? '') : '');
      return { ...a, state, calls: own.length, last, x: gap * i + gap / 2, y: ROW_Y };
    });
  });

  protected readonly all = computed(() => [this.top(), ...this.specialists()]);
  protected readonly involved = computed(() => this.all().filter((n) => n.state !== 'idle'));
  /** Agents at work now, or that took part in the latest answer. */
  protected readonly active = computed(() => this.involved().length);
  protected readonly chipTip = computed(() => {
    const names = this.involved().map((n) => n.name);
    if (this.chat.streaming()) return `Agents at work: ${names.join(', ') || 'Supervisor'} — open the agent graph`;
    return names.length ? `The latest answer used: ${names.join(', ')} — open the agent graph` : 'Agent graph — supervisor and its four specialists';
  });

  protected edge(n: AgentNode): string {
    const t = this.top();
    const y1 = t.y + 19;
    const y2 = n.y - 19;
    const mid = (y1 + y2) / 2;
    return `M ${t.x} ${y1} C ${t.x} ${mid}, ${n.x} ${mid}, ${n.x} ${y2}`;
  }

  protected outside(e: Event): void {
    if (this.open() && !this.host.contains(e.target as Node)) this.open.set(false);
  }
}

function status(steps: ChatStep[], working: boolean): { state: State; calls: number; last: string } {
  const visible = steps.filter((s) => s.tool !== 'delegate');
  const last = steps[steps.length - 1];
  const state: State = working || steps.some((s) => s.status === 'running')
    ? 'running'
    : steps.some((s) => s.status === 'error')
      ? 'error'
      : steps.length
        ? 'done'
        : 'idle';
  return { state, calls: visible.length, last: last ? (last.title ?? labelFor(last.tool)) : '' };
}
