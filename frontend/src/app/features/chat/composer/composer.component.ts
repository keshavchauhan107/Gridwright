import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { ApiService, SlashCommand } from '../../../core/api.service';
import { ChatService } from '../../../core/chat.service';
import { IMAGE_TYPES, MAX_IMAGE_BYTES, MAX_PHOTOS, prepareImage, uploadName } from '../../../core/image';
import { Attachment } from '../../../core/models';
import { WorkspaceStore } from '../../../core/workspace.store';
import { VoiceHelpComponent } from '../../voice/voice-help.component';
import { VoiceService } from '../../voice/voice.service';
import { IconComponent } from '../ui/icon.component';
import { AgentGraphComponent } from './agent-graph.component';
import { ModelMenuComponent } from './model-menu.component';

/** A photo in the composer: uploaded as soon as it is added, sent by id with the message. */
interface PendingPhoto {
  key: number;
  name: string;
  preview: string; // object URL
  status: 'uploading' | 'ready' | 'error';
  attachment?: Attachment;
  error?: string;
}

export interface ComposerSubmit {
  text: string;
  attachments: Attachment[];
}

/**
 * OpenUI Composer with photo attachments: pick, paste or drop images; each one uploads immediately and
 * shows as a removable thumbnail. Enter sends, Shift+Enter adds a line. The mic is Gridwright Voice
 * (docs/voice-control.md): in Command mode what is said is carried out, in Dictate mode it is typed here. The camera, for
 * showing something to the voice agent, is only there when the server allows one and this computer has one.
 */
@Component({
  selector: 'app-composer',
  imports: [IconComponent, AgentGraphComponent, ModelMenuComponent, VoiceHelpComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <form (submit)="$event.preventDefault(); submit()">
      @if (photos().length) {
        <ul class="photos">
          @for (p of photos(); track p.key) {
            <li [class]="p.status" [title]="p.error ?? p.name">
              <img [src]="p.preview" [alt]="p.name" />
              @if (p.status === 'uploading') { <span class="spinner" aria-label="Uploading"></span> }
              @if (p.status === 'error') { <span class="failed">!</span> }
              <button type="button" class="remove" [attr.aria-label]="'Remove ' + p.name" (click)="remove(p)"><app-icon name="x" /></button>
            </li>
          }
        </ul>
      }
      @if (menu().length) {
        <ul class="slash-menu" role="listbox" aria-label="Commands" data-testid="slash-menu">
          @for (c of menu(); track c.name; let i = $index) {
            @if (i === 0 || menu()[i - 1].category !== c.category) { <li class="cat" aria-hidden="true">{{ c.category }}</li> }
            <li role="option" [class.on]="i === picked()" [attr.aria-selected]="i === picked()"
              (mousedown)="$event.preventDefault(); choose(c)" (mouseenter)="picked.set(i)">
              <span class="name">/{{ c.name }}</span><span class="sum">{{ c.summary }}</span>
              <span class="use">{{ c.usage }}</span>
            </li>
          }
        </ul>
      } @else if (hint(); as h) {
        <div class="slash-hint" data-testid="slash-hint"><code>{{ h.usage }}</code> · e.g. <code>{{ h.example }}</code></div>
      }
      @if (voice.helpOpen()) {
        @defer (on immediate) { <app-voice-help /> }
      }
      @if (voice.question(); as q) {
        <!-- what the voice agent wants to know before it goes on; it can be answered by voice as well -->
        <div class="voice-ask" role="group" aria-label="Question from the voice agent" data-testid="voice-question">
          <span class="text" aria-live="polite">{{ q.text }}</span>
          @if (q.confirm) {
            <button type="button" class="yes" data-testid="voice-yes" (click)="voice.answer('yes')">Yes</button>
            <button type="button" data-testid="voice-no" (click)="voice.answer('no')">No</button>
          } @else {
            <button type="button" data-testid="voice-no" title="Leave it as it is" (click)="voice.answer('no')">Never mind</button>
          }
        </div>
      }
      @if (voice.reply(); as r) {
        <!-- the answer to a question asked by voice, until something else is said -->
        <div class="voice-reply" role="group" aria-label="Answer from the voice agent" data-testid="voice-reply">
          <div class="text" aria-live="polite">
            @if (r.asked) { <q>{{ r.asked }}</q> }
            <p>{{ r.text }}</p>
          </div>
          <button type="button" title="Close" aria-label="Close the answer" (click)="voice.showReply(null)"><app-icon name="x" /></button>
        </div>
      }
      @if (voice.connecting() || voice.listening() || voice.finishing() || voice.looking() || voice.recognised() || voice.speaking()) {
        <!-- what the voice hears (live), then the command it carried out -->
        <div class="voice-line" aria-live="polite" data-testid="voice-line">
          @if (voice.looking() && !voice.partial()) {
            @if (voice.looking() === 'screen') {
              <span class="pulse wait"></span><span class="heard" title="An AI model is looking at a picture of the map or the diagram">Looking at the screen…</span>
            } @else {
              <span class="pulse wait"></span><span class="heard" title="An AI model is looking at a picture from the camera">Looking at what you show…</span>
            }
          } @else if (voice.recognised(); as said) {
            <span class="heard ok"><app-icon name="check" />{{ said }}</span>
          } @else if (voice.connecting()) {
            <span class="pulse wait"></span><span class="heard">Starting {{ voice.engine() === 'gridwright-voice' ? 'Gridwright Voice' : 'voice input' }}…</span>
          } @else if (voice.finishing()) {
            <!-- the mic is off; Gridwright Voice is still recognising the last words (a second click on the mic gives them up) -->
            <span class="pulse wait"></span><span class="heard" title="Gridwright Voice is recognising the last words">Finishing…</span>
          } @else if (voice.partial(); as p) {
            <span class="pulse"></span><span class="heard live">{{ p.length > 120 ? '…' + p.slice(-120) : p }}</span>
          } @else if (voice.speaking()) {
            <span class="pulse wait"></span>
            <span class="heard" title="A computer voice is reading the reply">{{ voice.listening() ? 'Speaking — talk to interrupt, or say “stop”' : 'Speaking…' }}</span>
          } @else {
            <span class="pulse"></span>
            <span class="heard">{{ voice.mode() === 'dictate' ? 'Dictating — your words go into the message' : 'Listening — say a command or ask a question' }}</span>
          }
          <span class="engine" [title]="voice.engineLabel()">{{ voice.engine() === 'gridwright-voice' ? 'Gridwright Voice' : 'Browser' }}</span>
          <button type="button" class="help" data-voice-help-toggle title="What can I say?" aria-label="What can I say?"
            [attr.aria-expanded]="voice.helpOpen()" (click)="toggleHelp()">?</button>
        </div>
      }
      <textarea
        #box
        rows="1"
        [placeholder]="placeholder()"
        [value]="draft()"
        (input)="onInput($event)"
        (keydown)="onKey($event)"
        (keydown.enter)="onEnter($event)"
        (paste)="onPaste($event)"
      ></textarea>
      <div class="bar">
        <input #file type="file" hidden multiple [accept]="accept" (change)="onPick($event)" />
        <button type="button" class="tool" title="Add photos — or paste / drop them on the chat" aria-label="Add photos"
          [disabled]="photos().length >= maxPhotos" (click)="file.click()">
          <app-icon name="plus" />
        </button>
        <button type="button" class="tool" [class.on]="voice.listening()" [class.wait]="voice.connecting() || voice.finishing()" data-testid="voice"
          [title]="micTitle()" [attr.aria-pressed]="voice.listening()" (click)="voice.toggle()">
          <app-icon name="mic" />
        </button>
        <span class="modes" role="radiogroup" aria-label="Voice mode">
          <button type="button" role="radio" data-testid="voice-mode-command" [class.on]="voice.mode() === 'command'"
            [attr.aria-checked]="voice.mode() === 'command'" [title]="'Command mode — what you say is carried out: views, panels, zoom, studies, questions · ' + voice.engineLabel()"
            (click)="voice.setMode('command')"><app-icon name="command" /></button>
          <button type="button" role="radio" data-testid="voice-mode-dictate" [class.on]="voice.mode() === 'dictate'"
            [attr.aria-checked]="voice.mode() === 'dictate'" [title]="'Dictate mode — what you say is typed into the message, nothing is sent · ' + voice.engineLabel()"
            (click)="voice.setMode('dictate')"><app-icon name="type" /></button>
        </span>
        @if (store.camera(); as camera) {
          <button type="button" class="tool" [class.on]="camera === 'on'" [class.wait]="camera === 'starting'" data-testid="camera"
            [title]="camera === 'off' ? 'Camera — show a sketch or a nameplate and ask about it; nothing is sent until you ask' : 'Turn the camera off'"
            [attr.aria-pressed]="camera !== 'off'" (click)="camera === 'off' ? store.openPanel('camera') : store.closePanel('camera')">
            <app-icon name="camera" />
          </button>
        }
        @if (voice.canReply()) {
          <button type="button" class="tool" [class.on]="voice.speaking()" data-testid="voice-replies" aria-label="Read the replies aloud"
            [title]="voice.replies() ? 'A computer voice reads the replies to what you say — click to keep them silent' : 'The replies are silent — click to have a computer voice read them aloud'"
            [attr.aria-pressed]="voice.replies()" (click)="voice.setReplies(!voice.replies())">
            <app-icon [name]="voice.replies() ? 'volume' : 'muted'" />
          </button>
        }
        <span class="divider" aria-hidden="true"></span>
        <app-agent-graph />
        @if (streaming()) {
          <span class="elapsed" title="Time on this answer">
            <svg viewBox="0 0 24 24"><circle cx="12" cy="13" r="8" /><path d="M12 9v4l2.5 2.5M10 2h4" /></svg>{{ elapsed() }}
          </span>
        }
        <span class="spacer"></span>
        <app-model-menu />
        @if (streaming()) {
          <button type="button" class="send stop" title="Stop" aria-label="Stop" (click)="stop.emit()"><app-icon name="stop" /></button>
        } @else {
          <button type="submit" class="send" title="Send — Enter (Shift+Enter for a new line)" aria-label="Send" [disabled]="!canSend()"><app-icon name="send" /></button>
        }
      </div>
    </form>
  `,
  styleUrl: './composer.component.css',
})
export class ComposerComponent {
  private readonly api = inject(ApiService);
  readonly streaming = input(false);
  readonly placeholder = input('Message');
  readonly send = output<ComposerSubmit>();
  readonly stop = output<void>();
  readonly rejected = output<string>();

  protected readonly accept = IMAGE_TYPES.join(',');
  protected readonly maxPhotos = MAX_PHOTOS;
  protected readonly draft = signal('');
  /** Slash commands (loaded once); the menu shows while the first word is being typed after "/". */
  private readonly commands = signal<SlashCommand[]>([]);
  protected readonly picked = signal(0);
  private readonly menuClosed = signal(false);
  protected readonly menu = computed(() => {
    const d = this.draft();
    if (this.menuClosed() || !d.startsWith('/') || /\s/.test(d)) return [];
    const q = d.slice(1).toLowerCase();
    const all = this.commands();
    const hits = all.filter((c) => c.name.startsWith(q) || c.aliases.some((a) => a.startsWith(q)));
    const more = q ? all.filter((c) => !hits.includes(c) && (c.summary.toLowerCase().includes(q) || c.name.includes(q))) : [];
    return [...hits, ...more].slice(0, 12);
  });
  /** Usage of the command being typed ("/pv 1MW …"), shown above the box. */
  protected readonly hint = computed(() => {
    const m = /^\/(\S+)\s/.exec(this.draft());
    if (!m) return null;
    const name = m[1].toLowerCase();
    return this.commands().find((c) => c.name === name || c.aliases.includes(name)) ?? null;
  });
  protected readonly photos = signal<PendingPhoto[]>([]);
  protected readonly chat = inject(ChatService);
  protected readonly voice = inject(VoiceService);
  protected readonly store = inject(WorkspaceStore);
  /** The mic's tooltip names the mode and the engine in use. */
  protected readonly micTitle = computed(() => {
    const engine = this.voice.engineLabel();
    if (!this.voice.supported()) return 'Voice — not available in this browser (use Chrome or Edge)';
    if (this.voice.connecting()) return `Starting voice input — click to cancel · ${engine}`;
    if (this.voice.finishing()) return `Finishing — the last words are being recognised; click to give them up · ${engine}`;
    if (this.voice.listening()) return `Stop listening · ${engine}`;
    return this.voice.mode() === 'dictate'
      ? `Dictate — speak and the words are typed into the message · ${engine}`
      : `Voice commands — say “switch to schematic”, “zoom in”, “run a load flow” or ask a question · ${engine}`;
  });
  /** Seconds on the running answer, shown as "12s" / "1m 05s" next to the agents chip. */
  private readonly now = signal(Date.now());
  private startedAt = 0;
  protected readonly elapsed = computed(() => {
    const t = Math.max(0, Math.round((this.now() - this.startedAt) / 1000));
    return t < 60 ? `${t}s` : `${Math.floor(t / 60)}m ${String(t % 60).padStart(2, '0')}s`;
  });
  private readonly box = viewChild.required<ElementRef<HTMLTextAreaElement>>('box');
  private nextKey = 0;

  protected readonly canSend = computed(() => {
    const photos = this.photos();
    if (photos.some((p) => p.status === 'uploading')) return false;
    return !!this.draft().trim() || photos.some((p) => p.status === 'ready');
  });

  constructor() {
    this.chat.loadModels();
    this.api.chatCommands().subscribe({ next: (r) => this.commands.set(r.commands), error: () => this.commands.set([]) });
    let tick: ReturnType<typeof setInterval> | null = null;
    effect(() => {
      if (this.streaming()) {
        this.startedAt = Date.now();
        this.now.set(this.startedAt);
        tick ??= setInterval(() => this.now.set(Date.now()), 1000);
      } else if (tick) {
        clearInterval(tick);
        tick = null;
      }
    });
    inject(DestroyRef).onDestroy(() => tick && clearInterval(tick));
    // dictation types into this box
    const detach = this.voice.attach({
      draft: () => this.draft(), setDraft: (text) => this.setDraft(text), addFiles: (files) => this.addFiles(files),
    });
    inject(DestroyRef).onDestroy(() => {
      detach();
      this.voice.stop();
      this.photos().forEach((p) => URL.revokeObjectURL(p.preview));
    });
  }

  focus(): void {
    this.box().nativeElement.focus();
  }

  /** Start the message with `text` and leave the caret at its end for the user to finish. */
  prefill(text: string): void {
    this.setDraft(text);
    const box = this.box().nativeElement;
    box.focus();
    box.setSelectionRange(text.length, text.length);
  }

  /** Add images from the file picker, the clipboard or a drop on the chat. */
  addFiles(files: Iterable<File>): void {
    for (const file of files) {
      if (!IMAGE_TYPES.includes(file.type)) {
        this.rejected.emit(`${file.name} is not a PNG, JPEG, GIF or WebP image`);
      } else if (this.photos().length >= MAX_PHOTOS) {
        this.rejected.emit(`You can add up to ${MAX_PHOTOS} photos per message`);
        break;
      } else {
        void this.upload(file);
      }
    }
  }

  protected submit(): void {
    if (!this.canSend() || this.streaming()) return;
    const attachments = this.photos().flatMap((p) => (p.status === 'ready' && p.attachment ? [p.attachment] : []));
    this.send.emit({ text: this.draft().trim(), attachments });
    this.voice.messageSent();
    this.setDraft('');
    this.photos().forEach((p) => URL.revokeObjectURL(p.preview));
    this.photos.set([]);
  }

  protected toggleHelp(): void {
    if (this.voice.helpOpen()) this.voice.helpOpen.set(false);
    else this.voice.openHelp();
  }

  protected remove(photo: PendingPhoto): void {
    URL.revokeObjectURL(photo.preview);
    this.photos.update((list) => list.filter((p) => p.key !== photo.key));
  }

  protected onInput(event: Event): void {
    this.setDraft((event.target as HTMLTextAreaElement).value);
    this.picked.set(0);
    if (!this.draft().startsWith('/')) this.menuClosed.set(false);
  }

  protected onEnter(event: Event): void {
    const e = event as KeyboardEvent;
    if (e.shiftKey || e.isComposing || e.defaultPrevented) return; // defaultPrevented: the command menu took it
    e.preventDefault();
    this.submit();
  }

  /** Arrow keys move through the command menu, Enter / Tab take the command, Escape closes the menu. */
  protected onKey(event: KeyboardEvent): void {
    const items = this.menu();
    if (!items.length) {
      if (event.key === 'Escape') this.menuClosed.set(true);
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const step = event.key === 'ArrowDown' ? 1 : -1;
      this.picked.set((this.picked() + step + items.length) % items.length);
    } else if ((event.key === 'Enter' && !event.shiftKey) || event.key === 'Tab') {
      event.preventDefault();
      this.choose(items[Math.min(this.picked(), items.length - 1)]);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      this.menuClosed.set(true);
    }
  }

  /** Put "/name " in the box; commands without arguments are sent at once. */
  protected choose(cmd: SlashCommand): void {
    const bare = !/[<[]/.test(cmd.usage.replace(`/${cmd.name}`, ''));
    if (bare) {
      this.setDraft(`/${cmd.name}`);
      this.submit();
      return;
    }
    this.prefill(`/${cmd.name} `);
  }

  protected onPaste(event: ClipboardEvent): void {
    const files = Array.from(event.clipboardData?.files ?? []).filter((f) => f.type.startsWith('image/'));
    if (files.length) {
      event.preventDefault();
      this.addFiles(files);
    }
  }

  protected onPick(event: Event): void {
    const input = event.target as HTMLInputElement;
    this.addFiles(Array.from(input.files ?? []));
    input.value = ''; // allow picking the same file again
  }

  private setDraft(text: string): void {
    this.draft.set(text);
    const box = this.box().nativeElement;
    if (box.value !== text) box.value = text;
    box.style.height = 'auto';
    box.style.height = `${Math.min(box.scrollHeight, 160)}px`;
  }

  private async upload(file: File): Promise<void> {
    const photo: PendingPhoto = { key: this.nextKey++, name: file.name, preview: URL.createObjectURL(file), status: 'uploading' };
    this.photos.update((list) => [...list, photo]);
    const update = (patch: Partial<PendingPhoto>) =>
      this.photos.update((list) => list.map((p) => (p.key === photo.key ? { ...p, ...patch } : p)));
    try {
      const blob = await prepareImage(file);
      if (blob.size > MAX_IMAGE_BYTES) throw new Error('The photo is larger than 5 MB');
      const attachment = await firstValueFrom(this.api.uploadAttachment(blob, uploadName(file, blob)));
      update({ status: 'ready', attachment });
    } catch (err: any) {
      const error = err?.error?.detail ?? err?.message ?? 'Upload failed';
      update({ status: 'error', error });
      this.rejected.emit(`${file.name}: ${error}`);
    }
  }
}
