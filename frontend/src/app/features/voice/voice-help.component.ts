import { HttpClient } from '@angular/common/http';
import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, computed, inject, signal } from '@angular/core';

import { API } from '../../core/api.service';
import { VoiceService } from './voice.service';

/** One entry of the "What can I say?" help (GET /voice/commands). */
export interface VoiceCommandHelp {
  id: string;
  kind?: string;
  examples: string[];
  say?: string | null;
}

/** The command list, fetched once per page. */
let cached: VoiceCommandHelp[] | null = null;

/** Section titles by the first part of a command id ("view.schematic" → Views). */
const GROUPS: Record<string, string> = {
  view: 'Views', feeder: 'Feeders', map: 'Map', zoom: 'Map', route: 'Map', selection: 'Map', panel: 'Panels',
  drawer: 'Panels', overlay: 'Study overlays', study: 'Studies', validate: 'Studies', edit: 'Editing', undo: 'Editing',
  draw: 'Drawing', ask: 'Questions about the network', camera: 'Camera', chat: 'Assistant', control: 'Voice and approvals', approval: 'Voice and approvals',
  dictate: 'Voice and approvals', help: 'Voice and approvals', replies: 'Spoken replies',
};

/** At most this many examples in a section. */
const GROUP_EXAMPLES = 8;

/** Said when the server has no command list (an older backend). */
const FALLBACK = ['switch to schematic', 'zoom in', 'open the hierarchy', 'clear the selection', 'run a load flow', 'start dictation'];

/**
 * "What can I say?": the spoken commands with their examples (GET /voice/commands), above the composer. Loaded with
 * `@defer` the first time it opens, so it is not in the initial bundle. Esc, a click outside or × closes it.
 */
@Component({
  selector: 'app-voice-help',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(document:pointerdown)': 'outside($event)', '(document:keydown.escape)': 'close()', role: 'dialog', 'aria-label': 'What can I say?' },
  template: `
    <header>
      <strong>What can I say?</strong>
      <span class="sub">{{ voice.engineLabel() }} · {{ voice.mode() === 'dictate' ? 'Dictate mode' : 'Command mode' }}</span>
      <button type="button" class="x" aria-label="Close" (click)="close()">&times;</button>
    </header>
    <div class="list">
      @if (groups(); as list) {
        @for (g of list; track g.title) {
          <h4>{{ g.title }}</h4>
          <p>@for (e of g.examples; track e) { <q>{{ e }}</q> }</p>
        } @empty {
          <h4>Try</h4>
          <p>@for (e of fallback; track e) { <q>{{ e }}</q> }</p>
          <p class="note">Anything else is sent to the assistant as a question.</p>
        }
      } @else {
        <p class="note">Loading the commands…</p>
      }
    </div>
    <footer>Say “start dictation” to type by voice, “stop listening” to turn the microphone off. You can talk while a reply is
      being read: it stops for you.</footer>
  `,
  styles: `
    :host { position: absolute; left: 6px; right: 6px; bottom: calc(100% + 6px); z-index: 20; display: flex; flex-direction: column;
      max-height: min(420px, 60vh); background: #fff; border: 1px solid var(--line, #dfe3e8); border-radius: 12px;
      box-shadow: 0 8px 28px rgba(20, 30, 40, .16); overflow: hidden; animation: rise .14s ease-out; }
    @keyframes rise { from { opacity: 0; transform: translateY(6px); } }
    @media (prefers-reduced-motion: reduce) { :host { animation: none; } }
    header { display: flex; align-items: baseline; gap: 8px; padding: 10px 10px 8px 12px; border-bottom: 1px solid #eef0f3; font-size: 13px; }
    .sub { flex: 1; min-width: 0; font-size: 11.5px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .x { border: 0; background: none; font-size: 18px; line-height: 1; cursor: pointer; color: var(--muted); padding: 0 4px; }
    .x:hover { color: var(--text); }
    .list { overflow: auto; padding: 4px 12px 10px; }
    h4 { margin: 10px 0 4px; font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
    p { margin: 0; display: flex; flex-wrap: wrap; gap: 4px 6px; }
    q { font-size: 12.5px; color: var(--text); background: var(--surface-2, #f3f5f7); border-radius: 6px; padding: 2px 7px; quotes: '“' '”'; }
    .note { display: block; margin-top: 8px; font-size: 12px; color: var(--muted); }
    footer { padding: 8px 12px; border-top: 1px solid #eef0f3; font-size: 11px; color: var(--muted); background: #fafbfc; }
  `,
})
export class VoiceHelpComponent {
  protected readonly voice = inject(VoiceService);
  private readonly http = inject(HttpClient);
  private readonly host = inject(ElementRef).nativeElement as HTMLElement;
  protected readonly fallback = FALLBACK;
  private readonly commands = signal<VoiceCommandHelp[] | null>(cached);

  /** The commands grouped by area; null while loading. */
  protected readonly groups = computed(() => {
    const commands = this.commands();
    return commands && groupCommands(commands);
  });

  constructor() {
    if (!cached?.length) {
      this.http.get<unknown>(`${API}/voice/commands`).subscribe({
        next: (body) => this.commands.set((cached = parseCommands(body))),
        error: () => this.commands.set([]),
      });
    }
    inject(DestroyRef).onDestroy(() => this.voice.helpOpen.set(false));
  }

  protected close(): void {
    this.voice.helpOpen.set(false);
  }

  protected outside(e: Event): void {
    const target = e.target as Element | null;
    if (this.host.contains(target) || target?.closest?.('[data-voice-help-toggle]')) return;
    this.close();
  }
}

/**
 * The commands by area, at most eight examples each. Every command of a group has its turn before one shows a second way
 * to say it: "zoom in", "closer" and "enlarge the map" would else leave no room for "zoom to fit".
 */
export function groupCommands(commands: VoiceCommandHelp[]): { title: string; examples: string[] }[] {
  const groups = new Map<string, string[][]>();
  for (const c of commands) {
    const prefix = c.id.split('.')[0];
    const title = GROUPS[prefix] ?? (c.kind === 'chat' ? 'Assistant' : prefix.charAt(0).toUpperCase() + prefix.slice(1));
    groups.set(title, [...(groups.get(title) ?? []), c.examples]);
  }
  return [...groups].map(([title, lists]) => {
    const turns = Math.max(...lists.map((examples) => examples.length));
    const inTurn = Array.from({ length: turns }, (_, i) => lists.flatMap((examples) => examples.slice(i, i + 1))).flat();
    return { title, examples: [...new Set(inTurn)].slice(0, GROUP_EXAMPLES) };
  });
}

/** The help list from `{commands: [...]}` or a bare list; entries without examples are left out. */
export function parseCommands(body: unknown): VoiceCommandHelp[] {
  const list = Array.isArray(body) ? body : Array.isArray((body as { commands?: unknown })?.commands) ? (body as { commands: unknown[] }).commands : [];
  return list.flatMap((c) => {
    const entry = c as Partial<VoiceCommandHelp> | null;
    const examples = Array.isArray(entry?.examples) ? entry!.examples.filter((e): e is string => typeof e === 'string' && !!e.trim()) : [];
    return entry && typeof entry.id === 'string' && examples.length ? [{ id: entry.id, kind: entry.kind, examples, say: entry.say ?? null }] : [];
  });
}
