// Builds the OpenUI Lang programs of the chat shell from message fields, so every part of the chat output (steps,
// answer text, follow-ups, footer, live activity) renders through OpenUI (components in chat-library.ts).
// Framework-free and without OpenUI imports: it only writes program text, so it stays out of the lazy chunk.
import { Todo, agentLabel, labelFor } from '../../core/chat.service';
import { ChatStep } from '../../core/models';

/** Action type of a follow-up chip; the assistant message turns it into its followUp output. */
export const FOLLOW_UP = 'follow_up';

type Node = [component: string, ...args: unknown[]];

/** A value as an OpenUI Lang expression (strings as JSON, objects as {key: value}, null/undefined dropped). */
export function lit(value: unknown): string {
  if (value === null || value === undefined) return 'null';
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : 'null';
  if (typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) return `[${value.map(lit).join(', ')}]`;
  if (typeof value === 'object') {
    const entries = Object.entries(value).filter(([, v]) => v !== null && v !== undefined);
    return `{${entries.map(([k, v]) => `${k}: ${lit(v)}`).join(', ')}}`;
  }
  return JSON.stringify(String(value));
}

/** `root = Message([...])` with one statement per node; trailing missing arguments are left out. Null when empty. */
export function program(nodes: (Node | null | undefined | false)[]): string | null {
  const kept = nodes.filter((n): n is Node => !!n);
  if (!kept.length) return null;
  const lines = [`root = Message([${kept.map((_, i) => `m${i + 1}`).join(', ')}])`];
  kept.forEach(([component, ...args], i) => {
    while (args.length && (args[args.length - 1] === undefined || args[args.length - 1] === null)) args.pop();
    lines.push(`m${i + 1} = ${component}(${args.map(lit).join(', ')})`);
  });
  return lines.join('\n');
}

// ------------------------------------------------------------------------------------------------ steps

const KINDS: [RegExp, string][] = [
  [/^delegate$/, 'Specialist'],
  [/^write_todos$/, 'Plan'],
  [/^load_skill$/, 'Skill'],
  [/^run_load_flow$/, 'Load flow'],
  [/study|^what_if$/, 'Study'],
  [/^(validate_feeder|auto_fix|check_clearances)$/, 'Rules'],
  [/^thinking$/, 'Thinking'],
  [/^scope_check$/, 'Scope'],
  [/^web_search$/, 'Web search'],
  [/^search_knowledge$/, 'Standards'],
  [/^(remember|recall)$/, 'Memory'],
  [/^plan_route$/, 'Route'],
  [/^(change_view|clear_overlay|show_)/, 'Map'],
  [/^(export_|import_)/, 'File'],
  [/^(hierarchy_search|hierarchy_overview|list_|feeder_summary|similar_feeders|search_|recommend_|get_|find_)/, 'Lookup'],
  [/^(create_|edit_|set_|delete_|update_|apply_|undo_|add_)/, 'Edit'],
];

/** The type tag of a tool, e.g. Lookup, Study, Edit. */
export function kindOf(tool: string): string {
  return KINDS.find(([re]) => re.test(tool))?.[1] ?? 'Tool';
}

const MAX_ARG = 400;

function argLines(args: Record<string, unknown> | undefined): string[] {
  return Object.entries(args ?? {})
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => {
      const text = typeof v === 'string' ? v : JSON.stringify(v);
      return `${k}: ${text.length > MAX_ARG ? text.slice(0, MAX_ARG) + '…' : text}`;
    });
}

/** Summary markdown as one plain line (the step list is not a markdown surface). */
function plain(text: string | undefined): string | undefined {
  if (!text) return undefined;
  return text.replace(/\*\*|__|`/g, '').replace(/\s*\n+\s*(?:[-*]\s+)?/g, ' · ').trim() || undefined;
}

interface StepItem {
  kind: string;
  title: string;
  status: ChatStep['status'];
  agent?: string;
  summary?: string;
  why?: string[];
  input?: string[];
  output?: string[];
  steps?: StepItem[];
}

const THINKING = 'Thinking';
const TODO_MARK: Record<string, string> = { completed: '✓', done: '✓', in_progress: '◐' };

/** A stored plan step lists the plan itself (its arguments are the todos), not "Planning the steps / Done". */
function planItem(s: ChatStep, it: StepItem): StepItem {
  const todos = (s.args?.['todos'] as { task?: string; status?: string }[] | undefined) ?? [];
  if (!todos.length) return it;
  return {
    ...it,
    title: `Planned ${todos.length} step${todos.length > 1 ? 's' : ''}`,
    summary: undefined,
    input: undefined,
    output: todos.map((t) => `${TODO_MARK[t.status ?? ''] ?? '○'} ${t.task ?? ''}`),
  };
}

/**
 * The agent's reasoning ("Thinking" steps) goes into the step it leads to, as its "why", instead of a row of its own,
 * so each row is one action with the reason for it. Reasoning with no action after it (before the answer) stays a row.
 */
function attachReasoning(items: StepItem[]): StepItem[] {
  const out: StepItem[] = [];
  let pending: string[] | null = null;
  for (const it of items) {
    if (it.steps?.length) it.steps = attachReasoning(it.steps);
    if (it.kind === THINKING) {
      const lines = [it.title, ...(it.output ?? [])];
      pending = pending ? [...pending, ...lines] : lines;
      continue;
    }
    out.push(pending ? { ...it, why: pending } : it);
    pending = null;
  }
  if (pending) out.push({ kind: THINKING, title: pending[0], status: 'done', why: pending.slice(1) });
  return out;
}

function item(s: ChatStep, showAgent: boolean): StepItem {
  const summary = plain(s.summary);
  const progress = s.live?.map((l) => l.text) ?? s.details ?? [];
  const output = [...(summary ? [summary] : []), ...progress];
  const nested = s.steps;
  return {
    kind: kindOf(s.tool),
    title: s.title ?? labelFor(s.tool),
    status: s.status,
    agent: showAgent ? agentLabel(s.agent) || undefined : undefined,
    summary,
    input: argLines(s.args),
    output: s.status === 'running' ? progress : output,
    steps: nested?.length ? nested.map((c) => item(c, false)) : undefined,
  };
}

const MAIN_AGENTS = new Set(['', 'supervisor', 'planner']);

/**
 * Steps as a tree: a stored delegation step carries its specialist's steps (`steps`); in a running turn the
 * specialist's steps follow the delegation step, so they are moved under it. The plan appears once: as the latest
 * todo list in a stored answer, and not at all in a running turn (the live plan is shown above the steps). The
 * agent's reasoning is folded into the step it leads to.
 */
export function stepTree(steps: ChatStep[], live = false): StepItem[] {
  const out: StepItem[] = [];
  let plan: StepItem | null = null;
  let parent: StepItem | null = null;
  for (const s of steps) {
    if (s.tool === 'write_todos') {
      if (live) continue;
      if (plan) { // the latest todo list wins, in the place of the first
        Object.assign(plan, planItem(s, item(s, true)));
        continue;
      }
    }
    const specialist = !MAIN_AGENTS.has(s.agent ?? '');
    if (parent && specialist && s.tool !== 'delegate') {
      (parent.steps ??= []).push(item(s, false));
      continue;
    }
    const it = s.tool === 'write_todos' ? planItem(s, item(s, true)) : item(s, true);
    if (s.tool === 'write_todos') plan = it;
    out.push(it);
    parent = s.tool === 'delegate' ? it : null;
  }
  return attachReasoning(out);
}

// ------------------------------------------------------------------------------------------------ programs

export interface AnswerParts {
  steps: ChatStep[];
  text: string;
  fallback?: string | null;
  meta?: { time: string; model: string; modelId: string } | null;
  followUps?: string[];
}

/** Steps and answer text: shown before the message's cards. */
export function answerHead(p: AnswerParts): string | null {
  const tree = stepTree(p.steps);
  return program([tree.length ? ['Steps', tree] : null, p.text ? ['Text', p.text] : null]);
}

/** Built-in-planner note, footer and follow-ups: shown after the message's cards. */
export function answerTail(p: AnswerParts): string | null {
  return program([
    p.fallback
      ? ['Callout', `Built-in planner answered - no AI model was available: ${p.fallback}. It understands only simple, fixed requests, so the answer may not fit the question.`, 'warn']
      : null,
    p.meta && (p.meta.time || p.meta.model) ? ['Meta', p.meta.time || undefined, p.meta.model || undefined, p.meta.modelId || undefined] : null,
    p.followUps?.length ? ['FollowUps', p.followUps] : null,
  ]);
}

/** The running turn: what the agent is doing, its plan and the live steps. */
export function liveTurn(status: string, todos: Todo[], steps: ChatStep[]): string | null {
  const tree = stepTree(steps, todos.length > 0);
  return program([
    ['Activity', status || 'Thinking'],
    todos.length ? ['Todos', todos.map((t) => ({ task: t.task, status: t.status }))] : null,
    tree.length ? ['Steps', tree, true] : null,
  ]);
}
