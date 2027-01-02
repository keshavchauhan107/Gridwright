// Framework-free OpenUI component schemas for the Gridwright chat.
//
// Shared by the Angular renderer (library.ts) and the prompt generator (scripts/genui-prompt.mts), which
// writes the system prompt and spec the backend uses. Zod key order is the positional argument order in
// OpenUI Lang, so keep it in sync with backend/src/gridwright/agents/genui/.
import * as z from 'zod';

export const metricSchema = z.object({
  label: z.string(),
  value: z.union([z.string(), z.number()]),
  unit: z.string().optional(),
  tone: z.enum(['ok', 'warn', 'bad']).optional(),
});

export const findingSchema = z.object({
  rule: z.string().describe('Rule id, e.g. PROT-002'),
  severity: z.enum(['error', 'warning', 'info']),
  message: z.string(),
  fixable: z.boolean().optional(),
});

const Metrics = z.object({ items: z.array(metricSchema) });
const Table = z.object({
  columns: z.array(z.string()),
  rows: z.array(z.array(z.union([z.string(), z.number()]))),
  feederColumn: z.number().optional().describe('Index of the column holding feeder codes; rendered as map links'),
});
const Findings = z.object({
  items: z.array(findingSchema),
  feeder: z.string().optional(),
  more: z.number().optional().describe('How many findings were left out'),
});
const BarChart = z.object({
  title: z.string(),
  labels: z.array(z.string()),
  values: z.array(z.number()),
  unit: z.string().optional(),
  limit: z.number().optional().describe('Planning limit drawn as a line, e.g. 5 for 5 % voltage drop'),
});
const LineChart = z.object({
  title: z.string(),
  labels: z.array(z.string()).describe('X axis labels, e.g. hours 00..23'),
  series: z.array(z.object({
    name: z.string(),
    values: z.array(z.number()),
    axis: z.enum(['left', 'right']).optional().describe('right: drawn against the second unit (e.g. state of charge %)'),
  })),
  unit: z.string().optional(),
  unit2: z.string().optional().describe('Unit of the right axis'),
});
const Callout = z.object({ text: z.string(), tone: z.enum(['info', 'ok', 'warn', 'bad']).optional() });
export const sourceSchema = z.object({
  title: z.string(),
  url: z.string().describe('http(s) link, opened in a new tab'),
  excerpt: z.string().optional(),
  published: z.string().optional(),
});
const Sources = z.object({
  items: z.array(sourceSchema),
  label: z.string().optional().describe('What was searched, e.g. the query and the search service'),
});
const Button = z.object({
  label: z.string(),
  message: z.string().describe('Sent as the next user message when clicked'),
  variant: z.enum(['primary', 'secondary']).optional(),
});
const MapButton = z.object({
  label: z.string(),
  feeder: z.string().describe('Feeder code to show on the map'),
  view: z.enum(['geo', 'schematic']).optional(),
  element: z.string().optional().describe('Optional diagram reference from the result, e.g. transformer:T5'),
});
const Actions = z.object({ buttons: z.array(z.union([Button, MapButton])) });
const FeederForm = z.object({
  substation: z.string().optional().describe('Prefilled substation name or code'),
  destination: z.string().optional().describe('Prefilled destination place'),
});

const leaf = z.union([Metrics, Table, Findings, BarChart, LineChart, Callout, Sources, Actions]);
const Card = z.object({
  title: z.string(),
  children: z.array(leaf),
  subtitle: z.string().optional(),
});
const Stack = z.object({ children: z.array(z.union([Card, Metrics, Table, Findings, BarChart, LineChart, Callout, Sources, Actions, FeederForm])) });

/** Name, description and props of every component; order matters only for the prompt. */
export const SCHEMAS = {
  Stack: { props: Stack, description: 'Root container; stacks its children vertically.' },
  Card: { props: Card, description: 'Titled panel grouping related content, e.g. one feeder.' },
  Metrics: { props: Metrics, description: 'Row of key figures (label, value, unit). Tone colours a value ok, warn or bad.' },
  Table: { props: Table, description: 'Compact table. Keep to at most 6 columns and 15 rows.' },
  Findings: { props: Findings, description: 'Validation findings with rule id and severity.' },
  BarChart: { props: BarChart, description: 'Horizontal bar chart for a few labelled values, with an optional limit line.' },
  LineChart: { props: LineChart, description: 'Line chart over a sequence (e.g. 24 hours), several series, optional second axis.' },
  Callout: { props: Callout, description: 'One highlighted sentence: a warning, a note or a next step.' },
  Sources: { props: Sources, description: 'Collapsed list of web sources (title, link, excerpt) from web_search results; only URLs a tool returned.' },
  Actions: { props: Actions, description: 'Row of buttons.' },
  Button: { props: Button, description: 'Button that sends a follow-up message to the assistant.' },
  MapButton: { props: MapButton, description: 'Show a feeder or frame a schematic element without sending a message.' },
  FeederForm: { props: FeederForm, description: 'Form to plan a new feeder (substation, destination, DTs, RMUs, mode).' },
} as const;

// ---------------------------------------------------------------------------------------------- chat shell
// The parts of every assistant message (answer text, step timeline, follow-ups, footer, live activity) are OpenUI
// components too: the browser builds their programs from the message fields (chat-program.ts). They are kept out
// of SCHEMAS so the LLM prompt (npm run genui:prompt) does not offer them: the model never writes steps or
// follow-ups itself.

const stepFields = {
  kind: z.string().describe('Type tag, e.g. Lookup, Study, Specialist'),
  title: z.string(),
  status: z.enum(['running', 'done', 'error']),
  agent: z.string().optional(),
  summary: z.string().optional(),
  why: z.array(z.string()).optional().describe('The agent\'s reasoning before this step: first line shown, all when opened'),
  input: z.array(z.string()).optional().describe('Arguments, one "name: value" line each'),
  output: z.array(z.string()).optional().describe('Result lines: the summary, then progress lines'),
};
export const subStepSchema = z.object(stepFields);
export const stepSchema = z.object({ ...stepFields, steps: z.array(subStepSchema).optional().describe('A specialist\'s own steps') });
export const todoSchema = z.object({ task: z.string(), status: z.string() });

const Text = z.object({ markdown: z.string() });
const Steps = z.object({
  items: z.array(stepSchema),
  live: z.boolean().optional().describe('The turn is still running: no collapsed group, progress lines shown'),
});
const FollowUps = z.object({ items: z.array(z.string()) });
const Meta = z.object({ time: z.string().optional(), model: z.string().optional(), modelId: z.string().optional() });
const Todos = z.object({ items: z.array(todoSchema) });
const Activity = z.object({ text: z.string() });
const UsagePanel = z.object({ period: z.enum(['today', '7d', '30d', 'all']).optional() });
const Message = z.object({ children: z.array(z.union([Text, Steps, FollowUps, Meta, Todos, Activity, Callout])) });

export const CHAT_SCHEMAS = {
  Message: { props: Message, description: 'Root of a chat message part.' },
  Text: { props: Text, description: 'Answer text in markdown.' },
  Steps: { props: Steps, description: 'The tool calls of a turn, Claude Code style.' },
  FollowUps: { props: FollowUps, description: 'Suggested next messages.' },
  Meta: { props: Meta, description: 'Time to answer and the model that answered.' },
  Todos: { props: Todos, description: 'The plan of a running turn.' },
  Activity: { props: Activity, description: 'What the agent is doing now, with the loader.' },
  // written by the backend for /usage; it reads its figures from the API and keeps them up to date
  UsagePanel: { props: UsagePanel, description: 'Live metrics of the AI calls.' },
} as const;

export type ComponentName = keyof typeof SCHEMAS;
export type ChatComponentName = keyof typeof CHAT_SCHEMAS;

export const PROMPT_OPTIONS = {
  preamble:
    'You can show rich results in the chat with OpenUI Lang. Use it for numbers, tables, findings and ' +
    'next-step buttons; keep explanations in plain text.',
  additionalRules: [
    'Each chat message is rendered on its own: every fenced block is a complete program starting with root = Stack(...), never a partial update.',
    'Only use facts returned by tools; never invent feeder codes, equipment ids or numbers.',
    'Use at most one Card per feeder and keep tables short.',
    'Offer follow-ups as Button messages the user could have typed, e.g. "Validate feeder RVSD-11KV-013272".',
  ],
  inlineMode: true,
  toolCalls: false,
  bindings: false,
};
