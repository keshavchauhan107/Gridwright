import { Injectable, inject, signal } from '@angular/core';
import type { ActionEvent } from '@openuidev/angular-lang';
import { firstValueFrom } from 'rxjs';

import { buildScreenContext } from '../features/voice/screen-context';
import { ApiService, ChatModelOption } from './api.service';
import { Attachment, ChatEvent, ChatMessage, ChatStep, PendingAction, ThreadSummary, UiAction, View } from './models';
import { WorkspaceStore } from './workspace.store';

const THREAD_KEY = 'gridplan.thread';

export interface Todo {
  task: string;
  status: 'pending' | 'in_progress' | 'done';
}

/** Chat state and streaming logic for the assistant panel. */
@Injectable({ providedIn: 'root' })
export class ChatService {
  private readonly api = inject(ApiService);
  private readonly store = inject(WorkspaceStore);
  private abort: AbortController | null = null;
  /**
   * Map and panel actions streamed during a turn wait here: the map changes only once the answer is shown. The
   * final message carries every action, so these are a fallback for a turn that ends without one.
   */
  private deferred: UiAction[] = [];
  /** Actions already carried out while the turn ran (LIVE_ACTIONS), not repeated from the final message. */
  private appliedLive: UiAction[] = [];

  readonly threadId = signal<string | null>(readThread());
  readonly messages = signal<ChatMessage[]>([]);
  readonly streaming = signal(false);
  readonly status = signal('');
  readonly liveSteps = signal<ChatStep[]>([]);
  readonly todos = signal<Todo[]>([]);
  readonly pending = signal<PendingAction[]>([]);
  readonly threads = signal<ThreadSummary[]>([]);
  readonly threadsLoading = signal(false);
  /** A saved conversation is being loaded. */
  readonly opening = signal(false);

  async restore(): Promise<void> {
    const id = this.threadId();
    if (!id) return;
    this.opening.set(true);
    try {
      const thread = await firstValueFrom(this.api.thread(id));
      this.messages.set(thread.messages);
      this.pending.set(thread.pending);
      const lastFocus = [...thread.messages].reverse().flatMap((m) => m.actions).find((a) => a.type === 'focus_feeder');
      if (lastFocus?.feeder) await this.store.focusFeeder(lastFocus.feeder, lastFocus.view === '3d' ? 'geo' : lastFocus.view);
    } catch {
      this.newChat();
    } finally {
      this.opening.set(false);
    }
  }

  async loadThreads(): Promise<void> {
    this.threadsLoading.set(true);
    try {
      this.threads.set(await firstValueFrom(this.api.threads()).catch(() => []));
    } finally {
      this.threadsLoading.set(false);
    }
  }

  async deleteThread(id: string): Promise<void> {
    try {
      await firstValueFrom(this.api.deleteThread(id));
    } catch {
      this.store.notify('The chat could not be deleted', 'error');
      return;
    }
    this.threads.update((list) => list.filter((t) => t.id !== id));
    if (id === this.threadId()) this.newChat();
  }

  async open(id: string): Promise<void> {
    this.setThread(id);
    this.messages.set([]);
    await this.restore();
  }

  newChat(): void {
    this.stop();
    this.setThread(null);
    this.messages.set([]);
    this.pending.set([]);
    this.todos.set([]);
    this.liveSteps.set([]);
  }

  /** The model the user picked in the composer ("auto" = the configured order, with fallback). */
  readonly model = signal<string>(readModel());
  /** Models the backend can use; loaded once. */
  readonly models = signal<ChatModelOption[]>([]);
  private modelsLoaded = false;

  loadModels(): void {
    if (this.modelsLoaded) return;
    this.modelsLoaded = true;
    this.api.chatModels().subscribe({
      next: (r) => {
        this.models.set(r.models);
        const pick = this.model();
        if (pick !== 'auto' && !r.models.some((m) => m.id === pick)) this.setModel('auto'); // no longer configured
      },
      error: () => (this.modelsLoaded = false),
    });
  }

  setModel(id: string): void {
    this.model.set(id || 'auto');
    try {
      localStorage.setItem(MODEL_KEY, this.model());
    } catch { /* storage unavailable */ }
  }

  /**
   * Send a message. `opts.model` overrides the composer's model choice for this message only (a voice command
   * the rule planner understands is sent with "builtin::planner").
   */
  async send(text: string, attachments: Attachment[] = [], opts: { model?: string | null } = {}): Promise<void> {
    const content = text.trim();
    if ((!content && !attachments.length) || this.streaming()) return;
    const optimistic: ChatMessage = {
      id: `local-${Date.now()}`, role: 'user', content, created_at: new Date().toISOString(),
      steps: [], actions: [], suggestions: [], attachments,
    };
    this.messages.update((m) => [...m, optimistic]);
    this.streaming.set(true);
    this.status.set(attachments.length ? 'Looking at the photo' : 'Thinking');
    this.liveSteps.set([]);
    this.todos.set([]);
    this.deferred = [];
    this.appliedLive = [];
    this.abort = new AbortController();
    try {
      const body = {
        content,
        attachments: attachments.map((a) => a.id),
        context: buildScreenContext(this.store), // what is on screen (docs/voice-control.md §4)
        model: opts.model || (this.model() === 'auto' ? null : this.model()),
      };
      await this.api.streamMessage(this.threadId(), body, (event) => this.onEvent(event), this.abort.signal);
    } catch (err: any) {
      if (err?.name !== 'AbortError') this.pushAssistant(`Sorry, the request failed: ${err?.message ?? err}`);
    } finally {
      this.streaming.set(false);
      this.status.set('');
      this.abort = null;
      this.flushDeferred();
    }
  }

  /** A turn that failed or was stopped before its answer: keep the data fresh, but do not move the map. */
  private flushDeferred(): void {
    const refresh = this.deferred.filter((a) => a.type === 'refresh_hierarchy').slice(0, 1);
    this.deferred = [];
    if (refresh.length) void this.store.applyActions(refresh);
  }

  stop(): void {
    this.abort?.abort();
    this.streaming.set(false);
    this.status.set('');
  }

  async decide(action: PendingAction, approve: boolean): Promise<void> {
    const id = this.threadId();
    if (!id) return;
    this.pending.update((p) => p.filter((a) => a.id !== action.id));
    try {
      const result = await firstValueFrom(this.api.decide(id, action.id, approve));
      const message = result.message as ChatMessage;
      this.messages.update((m) => [...m, message]);
      await this.store.applyActions(message.actions ?? []);
    } catch (err: any) {
      this.pushAssistant(err?.error?.detail ?? 'The action could not be completed');
    }
  }

  /** Handle a click inside generative UI: map buttons move the map, everything else becomes a chat turn. */
  async handleUiAction(event: ActionEvent): Promise<void> {
    const params = event.params ?? {};
    if (event.type === 'focus_feeder' && typeof params['feeder'] === 'string') {
      const feeder = params['feeder'];
      const view = params['view'] as View | undefined;
      const element = params['element'];
      this.store.showCanvas();
      await this.store.focusFeeder(feeder, view);
      if (view === 'schematic' && typeof element === 'string' && element &&
          this.store.activeFeeder() === feeder && this.store.view() === view) {
        await this.store.applyActions([{ type: 'zoom_to_element', id: element }]);
      }
    } else if (event.type === 'open_url' && typeof params['url'] === 'string') {
      window.open(params['url'], '_blank', 'noopener');
    } else if (event.humanFriendlyMessage) {
      await this.send(event.humanFriendlyMessage);
    }
  }

  private onEvent(event: ChatEvent): void {
    switch (event.type) {
      case 'thread':
        this.setThread(event['thread'].id);
        break;
      case 'status':
        this.status.set(event['text']);
        break;
      case 'plan':
        this.todos.set(event['todos']);
        break;
      case 'tool': {
        const step: ChatStep = {
          agent: event['agent'], tool: event['tool'] ?? event['name'], status: event['status'], args: event['args'],
          title: event['title'], summary: event['summary'], details: event['details'],
        };
        this.liveSteps.update((steps) => {
          const idx = this.runningIndex(steps, step.tool);
          if (step.status !== 'running' && idx >= 0) {
            const copy = [...steps];
            copy[idx] = step;
            return copy;
          }
          return [...steps, step];
        });
        this.status.set(step.status === 'running' ? step.title ?? labelFor(step.tool) : 'Thinking');
        break;
      }
      case 'progress':
        this.liveSteps.update((steps) => {
          const idx = this.runningIndex(steps, event['tool']);
          if (idx < 0) return steps;
          const live = [...(steps[idx].live ?? [])];
          const at = live.findIndex((l) => l.key === event['key']);
          if (at >= 0) live[at] = { key: event['key'], text: event['text'] };
          else live.push({ key: event['key'], text: event['text'] });
          const copy = [...steps];
          copy[idx] = { ...steps[idx], live };
          return copy;
        });
        break;
      case 'action': {
        const action = event['action'] as UiAction;
        if (LIVE_ACTIONS.has(action.type)) {
          this.appliedLive.push(action);
          void this.store.applyActions([action]);
        } else {
          this.deferred.push(action); // applied with the final message, after the answer is on screen
        }
        break;
      }
      case 'approval':
        this.pending.update((p) => [...p, event['action'] as PendingAction]);
        break;
      case 'message': {
        const message = event['message'] as ChatMessage;
        this.messages.update((m) => [...m, message]);
        const done = new Set(this.appliedLive.map((a) => JSON.stringify(a)));
        this.deferred = [];
        // after the answer renders: the map, overlays and panels change only once the turn is complete
        const actions = (message.actions ?? []).filter((a) => !done.has(JSON.stringify(a)));
        if (actions.length) requestAnimationFrame(() => void this.store.applyActions(actions));
        break;
      }
      case 'error':
        this.pushAssistant(event['message']);
        break;
    }
  }

  /** The latest running step of this tool (specialists may run the same tool nested). */
  private runningIndex(steps: ChatStep[], tool: string): number {
    for (let i = steps.length - 1; i >= 0; i--) if (steps[i].tool === tool && steps[i].status === 'running') return i;
    return -1;
  }

  private pushAssistant(content: string): void {
    this.messages.update((m) => [...m, {
      id: `local-${Date.now()}`, role: 'assistant', content, created_at: new Date().toISOString(),
      steps: [], actions: [], suggestions: [],
    }]);
  }

  private setThread(id: string | null): void {
    this.threadId.set(id);
    try {
      if (id) localStorage.setItem(THREAD_KEY, id);
      else localStorage.removeItem(THREAD_KEY);
    } catch { /* storage unavailable */ }
  }
}

function readThread(): string | null {
  try {
    return localStorage.getItem(THREAD_KEY);
  } catch {
    return null;
  }
}

const LABELS: Record<string, string> = {
  hierarchy_search: 'Looking up the hierarchy', hierarchy_overview: 'Reviewing the hierarchy',
  create_hierarchy_element: 'Creating a hierarchy element', update_hierarchy_element: 'Updating the hierarchy',
  list_feeders: 'Finding feeders', feeder_summary: 'Summarising the feeder',
  plan_route: 'Planning the cable route', create_feeder: 'Designing the feeder', edit_feeder: 'Editing the network',
  set_switch: 'Operating a switch', undo_last_change: 'Undoing the last change',
  set_feeder_status: 'Updating feeder status', delete_feeder: 'Deleting the feeder',
  validate_feeder: 'Validating the feeder', auto_fix: 'Applying fixes', run_load_flow: 'Running load flow',
  check_clearances: 'Checking clearances',
  search_equipment: 'Searching the equipment catalogue', recommend_equipment: 'Recommending equipment',
  search_knowledge: 'Checking planning standards', similar_feeders: 'Finding similar feeders',
  remember: 'Saving a note', recall: 'Recalling notes', change_view: 'Updating the view',
  export_nahb: 'Exporting the network file', write_todos: 'Planning the steps', load_skill: 'Loading instructions',
  delegate: 'Asking a specialist', import_sld_sketch: 'Reading the hand-drawn SLD',
};

/** Actions carried out as soon as they stream in: the hand-drawn SLD review opens while the reading is narrated. */
const LIVE_ACTIONS = new Set<string>(['open_sketch']);

/** Plain-language description of a tool call, for display in the chat. */
export function labelFor(tool: string): string {
  if (LABELS[tool]) return LABELS[tool];
  const text = tool.replace(/_/g, ' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

const AGENTS: Record<string, string> = { hierarchy: 'Hierarchy specialist', designer: 'Design specialist',
  validator: 'Validation specialist', analyst: 'Analysis specialist' };

/** Display name of the agent behind a step; empty for the main assistant. */
export function agentLabel(agent?: string | null): string {
  if (!agent || agent === 'supervisor' || agent === 'planner') return '';
  return AGENTS[agent] ?? `${agent.charAt(0).toUpperCase()}${agent.slice(1)} specialist`;
}

const MODEL_KEY = 'gridplan.chatModel';

function readModel(): string {
  try {
    return localStorage.getItem(MODEL_KEY) || 'auto';
  } catch {
    return 'auto';
  }
}
