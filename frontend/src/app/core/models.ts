// Types mirroring the Gridwright API (FastAPI / Pydantic models).
import type { DiagramFile } from 'ngx-sldeditor';

export type View = 'geo' | 'schematic';
export type Severity = 'error' | 'warning' | 'info';

export interface TreeNode {
  level: 'region' | 'sub_region' | 'substation' | 'feeder';
  code: string;
  name: string;
  children: TreeNode[];
  mode?: View;
  status?: 'draft' | 'approved' | 'imported';
  /** Feeders: whether the map (coordinates) and the single-line diagram (a network) can draw it. */
  has_map?: boolean;
  has_sld?: boolean;
  location?: [number, number];
}

export interface Meta {
  version: string;
  database: boolean;
  llm: { enabled: boolean; planner: string; keys: number };
  typical_equipment: Record<string, string>;
  /** Feeder voltage of the utility, learned from its networks. */
  nominal_kv?: number;
  /** The 3D service is configured: there is a 3D view. */
  scenes?: boolean;
  enums: Record<string, unknown>;
}

export interface FeatureCollection {
  type: 'FeatureCollection';
  features: GeoFeature[];
  bbox: [number, number, number, number] | null;
  properties: Record<string, unknown>;
}

export interface GeoFeature {
  type: 'Feature';
  id: string;
  geometry: { type: 'Point' | 'LineString'; coordinates: number[] | number[][] };
  properties: Record<string, any>;
}

export interface Finding {
  rule_id: string;
  severity: Severity;
  title: string;
  message: string;
  feeder_code: string;
  element_ids: string[];
  suggestion?: string | null;
  /** The automatic fix, when the rule has one. */
  fix?: unknown;
}

export interface ChatStep {
  agent?: string;
  tool: string;
  args?: Record<string, unknown>;
  status: 'running' | 'done' | 'error';
  /** What is being done to what, e.g. "Validating RVSD-11KV-013272 against the planning rules". */
  title?: string;
  /** One line on the result. */
  summary?: string;
  /** Progress lines the tool reported while it ran (stored with the answer). */
  details?: string[];
  /** Live progress lines by key while the step runs. */
  live?: { key: string; text: string }[];
  /** A delegation step's own steps (the specialist's tool calls), stored with the answer. */
  steps?: ChatStep[];
}

/** A Gridwright Study result's main table (devices, banks, nodes); rows point at map elements. */
export interface StudyTable {
  title: string;
  columns: string[];
  rows: { cells: (string | number | null)[]; ref?: string | null; lonlat?: [number, number] | null }[];
}

/** `current`: solved on the network as it is now. `changed`: the network was edited since. `unknown`: cannot tell. */
export type NetworkState = 'current' | 'changed' | 'unknown';

/** One study run and where it came from, as `GET /studies` lists it; an open result also has the last two. */
export interface StudyRun {
  study_id: string;
  study_types: string[];
  scenario_name: string | null;
  /** When it was asked for (ISO 8601, UTC). */
  created: string | null;
  /** Identity of the network, its equipment and the substation it was solved on. */
  input_revision: string | null;
  network_state: NetworkState;
  engine_version: string | null;
  service_version: string | null;
  /** The earlier study it repeats. */
  rerun_of: string | null;
  /** Values used for missing data. */
  assumptions?: { element?: string; field: string; value: unknown; reason?: string }[];
  findings?: number;
}

/** A Gridwright Study map overlay (gridwright-study/docs/contracts/overlay.schema.json). */
export interface StudyOverlay {
  study_id: string;
  name: string;
  feeder: string;
  level?: number;
  legend: { title?: string; kind: 'sequential' | 'diverging' | 'categorical'; unit: string; stops: [number, string][]; worse?: string; limits?: number[] };
  values: { id: string; value: number; rank?: number; label?: string }[];
  markers?: { type: 'FeatureCollection'; features: { type: 'Feature'; geometry: { type: 'Point'; coordinates: [number, number] }; properties: { kind: string; label: string; ref?: string } }[] };
}

/** Panels a voice command or an agent can open or close (`open_panel`, `close_panel`; docs/voice-control.md §6.1). */
export type UiPanel = 'chat' | 'drawer' | 'hierarchy' | 'layers' | 'search' | 'findings' | 'properties' | 'map_toolbar' | 'help' | 'camera';

export interface UiAction {
  type: 'focus_feeder' | 'refresh_hierarchy' | 'fly_to' | 'show_route' | 'show_findings' | 'download' | 'open_sketch' | 'place_substation' | 'show_overlay' | 'show_clearances' | 'clear_overlay' | 'set_view' | 'zoom' | 'open_panel' | 'close_panel' | 'clear_selection' | 'clear_route' | 'select_elements' | 'zoom_to_element' | 'open_properties' | 'network_changed' | 'read_sketch';
  /** Panel to open (open_panel) or close (close_panel, which also takes "all"). */
  panel?: UiPanel | 'all';
  /**
   * The voice agent's element actions (docs/voice-agent.md §12) name elements by ref, as validation findings do:
   * `<device type>:<id>` (transformer:TR-7), `node:<id>`, `section:<id>`. select_elements: `ids`;
   * zoom_to_element and open_properties: `id`. network_changed (an edit made by voice, already stored): the
   * `feeder` to load again and the `ids` that were drawn or changed.
   */
  ids?: string[];
  id?: string;
  /** Gridwright Study result and overlay to draw (show_overlay). */
  study_id?: string;
  overlay?: string;
  level?: number | null;
  /** Substation to place on the map (place_substation). */
  code?: string;
  name?: string;
  /** read_sketch: what was said about the drawing in front of the camera, with `name` for the new feeder. */
  substation?: string;
  voltage_kv?: number;
  /** Sketch job to open in the review panel (open_sketch). */
  sketch?: string;
  feeder?: string;
  /** focus_feeder: the view to show the feeder in; set_view and show_overlay: the view to switch to. */
  view?: View | '3d';
  lonlat?: [number, number];
  /** fly_to: the zoom level to fly to; zoom: one step in or out, fit (the selection or active feeder) or a level. */
  zoom?: number | 'in' | 'out' | 'fit';
  coordinates?: [number, number][];
  findings?: Finding[];
  url?: string;
}

/**
 * What is on screen, sent with every chat message and voice utterance (docs/voice-control.md §4). Built from the
 * WorkspaceStore by `features/voice/screen-context.ts`; empty values are dropped and lists capped.
 */
export interface ScreenContext {
  view?: View;
  active_feeder?: string;
  active_feeder_name?: string;
  /** What is selected on the map or in the single-line diagram (at most 50). */
  selection?: { type: string; id: string; label?: string }[];
  /** The device whose properties panel is open. */
  selected?: { type: string; id: string };
  panels?: {
    chat?: boolean;
    drawer?: boolean;
    drawer_tab?: string;
    search?: boolean;
    properties?: boolean;
    findings?: number;
    sketch_job?: string | null;
    /** The toolbar at the bottom (map and diagram) is there; folded, only its "Tools" tab is. */
    map_toolbar?: boolean;
    sld_strip?: boolean;
    /** The "What can I say?" list is open. */
    help?: boolean;
  };
  map?: { center?: [number, number]; zoom?: number; bbox?: [number, number, number, number] };
  sld?: { open?: boolean; has_selection?: boolean; status?: string };
  /** The active drawing or placing tool id. */
  tool?: string;
  overlay?: { study_id: string; name: string };
  last_study_id?: string;
  /** Left out when there is none, or none may be used. */
  camera?: 'on' | 'off';
  /** V2: drawing by voice. */
  draw_cursor?: { element_id: string; direction: string };
}

export type VoiceDecisionKind = 'ui' | 'chat' | 'control' | 'dictate' | 'none';
/** What the voice agent looks at: the map or the diagram, what the camera shows, or its last seconds. */
export type LookAt = 'screen' | 'camera' | 'clip';
export type VoiceControl =
  | 'stop' | 'cancel' | 'confirm' | 'reject' | 'dictate_on' | 'dictate_off' | 'new_chat' | 'help'
  | 'speak_on' | 'speak_off' | 'repeat';

/** What a spoken sentence means (POST /voice/route, and `decision` on a stream's `final` event; §6). */
export interface VoiceDecision {
  kind: VoiceDecisionKind;
  command_id?: string | null;
  /**
   * 1 catalogue, 2 small LLM (V2), 3 forwarded unmatched to chat, 4 the voice agent (V4): its `actions` apply first,
   * also for kind `chat` (then `chat_text` is the planning request it rewrote).
   */
  tier?: 1 | 2 | 3 | 4;
  /** The transcript as heard. */
  text: string;
  normalised?: string;
  /** kind=ui. */
  actions?: UiAction[];
  /** kind=chat: the (normalised) text to send. */
  chat_text?: string | null;
  /** kind=chat: the model for this message; null = the user's choice in the composer. */
  model?: string | null;
  control?: VoiceControl | null;
  /** Short confirmation for a toast. */
  say?: string | null;
  /** What to read aloud, written for the ear ("T R 7"): answers, questions, what was drawn and what went wrong. */
  speak?: string | null;
  slots?: Record<string, unknown>;
  /**
   * The transcript was unreliable (Gridwright Voice's no_speech_prob / avg_logprob past the backend's thresholds): a
   * control or chat decision came back as kind `none` with `say` = 'Did you say "..."?' and is only shown, not done.
   */
  low_confidence?: boolean;
  /** Already carried out from the stream's `agent` event, before the transcript was there: shown, not done again. */
  applied?: boolean;
  /**
   * The app's open question: `confirm` is answered by yes or no (said, or the buttons, which send the word), `answer`
   * by anything else ("75 kVA"). It may be an earlier decision's question, still open after a look around.
   */
  ask?: 'confirm' | 'answer' | null;
  question?: string | null;
  /** An edit could not be stored: `say` tells why. */
  failed?: boolean;
  /** `say` answers a question: it stays on screen until something else is said, longer than a confirmation does. */
  is_answer?: boolean;
  /**
   * The voice agent wants to see something: carry out the actions, then send a picture of `look_at` with this id
   * (POST /voice/look). The answer to that is the rest of the decision.
   */
  look?: string | null;
  look_at?: LookAt;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  /** How long the answer took (assistant messages). */
  duration_ms?: number | null;
  /** "<provider>::<model>" that answered, or "planner" (the built-in planner, no AI model). */
  model?: string | null;
  /** Why no AI model answered, e.g. "Gemini rate-limited · OpenRouter out of credit". */
  fallback?: string | null;
  content: string;
  created_at: string;
  steps: ChatStep[];
  actions: UiAction[];
  suggestions: string[];
  agent?: string | null;
  /** Generative UI: OpenUI Lang programs rendered below the text. */
  ui?: string[];
  /** Photos sent with a user message. */
  attachments?: Attachment[];
}

/** An uploaded chat photo; `url` serves the image. */
export interface Attachment {
  id: string;
  name: string;
  media_type: string;
  size: number;
  url: string;
}

/** One entry of the chat history list. */
export interface ThreadSummary {
  id: string;
  title: string;
  updated_at: string;
  messages: number;
}

export interface PendingAction {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  description: string;
}

export interface Thread {
  id: string;
  title: string;
  messages: ChatMessage[];
  pending: PendingAction[];
}

export interface ChatEvent {
  type: 'thread' | 'status' | 'plan' | 'tool' | 'progress' | 'action' | 'approval' | 'message' | 'error' | 'done';
  [key: string]: any;
}

export interface Place {
  name: string;
  lonlat: [number, number];
  kind: string;
  source: string;
  ref?: string | null;
}

export interface Equipment {
  type: string;
  id: string;
  rated_kv?: number | null;
  phases?: number | null;
  rated_current_a?: number | null;
  rated_kva?: number | null;
  description?: string | null;
  params?: Record<string, number | string | boolean>;
  source?: string;
}

export interface NetworkDevice {
  id: string;
  type: string;
  section_id: string;
  location: 'from' | 'to' | 'body';
  equipment_id: string | null;
  phase: string | null;
  state: 'open' | 'closed';
  length_m: number | null;
  normal_feeding_node: string | null;
  label: string | null;
  attributes: Record<string, unknown>;
}

export interface CustomerLoad {
  device_id: string;
  customer_id: string;
  consumer_class: string;
  kva: number;
  power_factor_pct: number;
  phase: string;
  load_year?: number | null;
}

/** GET /feeders/{code}/devices/{type}/{id}: what the properties panel edits. */
export interface DeviceDetail {
  feeder: string;
  device: NetworkDevice;
  section: { id: string; from_node: string; to_node: string; phase: string } | null;
  siblings: { type: string; id: string; equipment_id: string | null; state: string }[];
  loads: CustomerLoad[];
  equipment_type: string | null;
  equipment: Equipment | null;
  equipment_missing: boolean;
  /** Nameplate (from the library record) and settings (per device), docs/sld-document.md §6. */
  properties?: DeviceProperty[];
}

// ------------------------------------------------------------------ hand-drawn SLD import (sketches)

export type SketchStatus = 'uploaded' | 'preprocessing' | 'recognising' | 'needs_review' | 'approved' | 'rejected' | 'failed';
export type AttrStatus = 'read' | 'suggested' | 'user' | 'missing';
export type ConnStatus = 'confirmed' | 'proposed' | 'ambiguous' | 'rejected';

export interface SketchBox { x0: number; y0: number; x1: number; y1: number }

export interface SketchAttribute {
  value: number | string | boolean | null;
  unit: string;
  status: AttrStatus;
  text?: string | null;
  reason?: string | null;
  confidence: number;
}

export interface SketchTerminal { id: string; equipment_id: string; sequence: number; point: [number, number] | null }

export interface SketchEquipment {
  id: string;
  symbol: string;
  cim_class: string | null;
  name: string | null;
  terminals: SketchTerminal[];
  attributes: Record<string, SketchAttribute>;
  bbox: SketchBox | null;
  confidence: number;
  intended_isolated: boolean;
}

export interface SketchNode { id: string; point: [number, number] | null; junction: boolean; label?: string | null }

export interface SketchConnection {
  id: string;
  terminal_id: string;
  node_id: string;
  status: ConnStatus;
  confidence: number;
  evidence: string[];
  source: string;
}

export interface SketchIssue {
  id: string;
  kind: string;
  severity: Severity;
  element_ids: string[];
  message: string;
  resolved: boolean;
  resolution?: string | null;
}

export interface SketchIR {
  source: { file_name: string; width: number; height: number; preprocessing: string[] };
  meta: { feeder_name: string | null; substation_code: string | null; voltage_kv: number | null; notes: string[] };
  equipment: SketchEquipment[];
  nodes: SketchNode[];
  connections: SketchConnection[];
  issues: SketchIssue[];
  wires: { id: string; points: [number, number][]; node_id: string | null }[];
  texts: { id: string; text: string; bbox: SketchBox | null; equipment_id: string | null }[];
}

export interface SketchJob {
  id: string;
  status: SketchStatus;
  file_name: string;
  media_type: string;
  substation_code: string | null;
  feeder_name: string | null;
  feeder_code: string | null;
  error: string | null;
  model: string | null;
  revision: number;
  created_at: string;
}

/** Progress of a drawing being read (GET /sketches/{id} while it is processed). */
export interface LiveStage {
  key: string;
  label: string;
  status: 'pending' | 'running' | 'done' | 'skipped' | 'error';
  detail: string | null;
  seconds: number | null;
}

export interface SketchLive {
  stages: LiveStage[];
  width: number | null;
  height: number | null;
  symbols: { id: string; symbol: string; label: string | null; bbox: SketchBox; confidence: number }[];
  wires: [number, number][][];
}

export interface SketchView {
  live?: SketchLive | null;
  job: SketchJob;
  revision: number;
  ir: SketchIR | null;
  findings: Finding[];
  counts: Record<Severity, number>;
  can_approve: boolean;
  needs_warning_acceptance: boolean;
  preview: FeatureCollection | null;
  summary: Record<string, any>;
  assumptions: string[];
  element_map: Record<string, string[]>;
  node_map: Record<string, string>;
  images: Record<string, string>;
  /** Single-line diagram of the proposed network; `meta.gridplan.underlay` is the drawing it was read from. */
  sld?: SldDocument | null;
}

/** POST /sketches/{id}/auto-complete: `approved` is set when the feeder was created. */
export interface SketchAutoComplete {
  view: SketchView;
  approved: { feeder: { code: string; name: string } } | null;
  remaining: Finding[];
}

// ---------------------------------------------------------------- single-line diagram (docs/sld-document.md)
/** The SLD document: the editor's `DiagramFile` with the platform's `ref` / `equipment` / `meta.gridplan` fields. */
export type SldDocument = DiagramFile;

/** GET /feeders/{code}/sld, POST /feeders/{code}/sld/layout. */
export interface SldView {
  feeder_code: string;
  revision: number;
  diagram: SldDocument;
}

/** PUT /feeders/{code}/sld. */
export interface SldSaveResult {
  feeder_code: string;
  revision: number;
  diagram: SldDocument;
  network_changed: boolean;
  commands: number;
  summary: string[];
  findings?: Finding[];
}

export type PropertyGroup = 'nameplate' | 'setting';
export type PropertyType = 'number' | 'integer' | 'string' | 'boolean' | 'enum';
export type PropertyValue = number | string | boolean | null;

/** One entry of the equipment property registry (GET /equipment/properties). */
export interface PropertyDef {
  key: string;
  label: string;
  group: PropertyGroup;
  type: PropertyType;
  unit?: string | null;
  source?: string | null;
  default?: PropertyValue;
  minimum?: number | null;
  maximum?: number | null;
  options?: string[] | null;
  help?: string | null;
}

/** A property of one device (GET /feeders/{code}/devices/{type}/{id} → `properties`). */
export interface DeviceProperty extends PropertyDef {
  value: PropertyValue;
  editable: boolean;
  is_default: boolean;
}

export interface SketchSymbol { key: string; label: string; cim_class: string; platform: string; terminals: number | 'many'; required: string[] }

export type UsagePeriod = 'today' | '7d' | '30d' | 'all';

/** Counts, tokens and times of a group of AI calls; times are of answered calls only, null without any. */
export interface UsageFigures {
  calls: number;
  errors: number;
  error_pct: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  avg_ms: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
  max_ms: number | null;
}

/** One AI call. `id` is null for calls of an earlier run of the app: their text was not kept. Times in epoch seconds. */
export interface LlmCall {
  id: string | null;
  at: number;
  model: string;
  provider: string;
  purpose: string;
  status: 'running' | 'ok' | 'error' | 'cancelled';
  ms: number;
  first_token_ms: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost: number | null;
  error: string | null;
  question: string | null;
  turn: string | null;
}

export interface LlmCallDetail extends LlmCall {
  messages: { role: string; text: string }[];
  tools_offered: string[];
  reply: string;
  reasoning: string;
  tool_calls: { name: string; arguments: string }[];
  finish_reason: string;
  attempts: string[];
}

/** GET /chat/usage (backend llm/usage.py). */
export interface LlmUsage {
  period: UsagePeriod;
  /** memory: no database, so the history starts with the app. */
  source: 'database' | 'memory';
  truncated: boolean;
  now: number;
  live: {
    running: LlmCall[];
    calls_last_minute: number;
    tokens_last_minute: number;
    started_at: number;
    calls: number;
    errors: number;
    tokens: number;
    cost: number | null;
  };
  totals: UsageFigures;
  series: { step: 'hour' | 'day' | 'week'; points: { at: number; calls: number; errors: number; total_tokens: number; p50_ms: number | null }[] };
  models: (UsageFigures & { model: string; last_at: number })[];
  purposes: (UsageFigures & { purpose: string; last_at: number })[];
  tools: { tool: string; calls: number; errors: number; p50_ms: number; max_ms: number }[];
  /** Equal failures of a model counted together, `at` the latest. */
  errors: { at: number; model: string; error: string; count: number }[];
  calls: LlmCall[];
  keys: {
    provider: string;
    key: string;
    requests: number;
    cooling_down_s: number;
    free_today?: number;
    free_last_minute?: number;
    free_limit_day?: number;
    free_used_up?: boolean;
  }[];
}
