import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  OnInit,
  afterNextRender,
  computed,
  inject,
  signal,
  viewChild,
} from '@angular/core';

import { ChatService } from '../../core/chat.service';
import { ChatMessage } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';
import { ComposerComponent, ComposerSubmit } from './composer/composer.component';
import { ChatSidebarComponent } from './sidebar/sidebar.component';
import { ApprovalCardComponent } from './thread/approval-card.component';
import { AssistantMessageComponent } from './thread/assistant-message.component';
import { MessageLoadingComponent } from './thread/message-loading.component';
import { ThreadHeaderComponent } from './thread/thread-header.component';
import { UserMessageComponent } from './thread/user-message.component';
import { Starter, WelcomeScreenComponent } from './thread/welcome-screen.component';
import { DotMatrixLoaderComponent } from './ui/dot-matrix-loader.component';
import { IconComponent } from './ui/icon.component';

const AGENT_NAME = 'Gridwright';

/**
 * The chat, structured like OpenUI's AgentInterface: Sidebar (new chat + thread list), ThreadHeader,
 * ScrollArea with WelcomeScreen / Messages / MessageLoading, and the Composer. Assistant answers render
 * their generative UI with OpenUI; photos can be picked, pasted or dropped anywhere on the panel.
 */
@Component({
  selector: 'app-chat-panel',
  imports: [
    ApprovalCardComponent,
    AssistantMessageComponent,
    ChatSidebarComponent,
    ComposerComponent,
    DotMatrixLoaderComponent,
    IconComponent,
    MessageLoadingComponent,
    ThreadHeaderComponent,
    UserMessageComponent,
    WelcomeScreenComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    '[class.dragging]': 'dragging()',
    '(dragover)': 'onDragOver($event)',
    '(dragleave)': 'onDragLeave($event)',
    '(drop)': 'onDrop($event)',
  },
  templateUrl: './chat-panel.component.html',
  styleUrl: './chat-panel.component.css',
})
export class ChatPanelComponent implements OnInit {
  protected readonly chat = inject(ChatService);
  protected readonly store = inject(WorkspaceStore);
  private readonly scroller = viewChild.required<ElementRef<HTMLDivElement>>('scroller');
  private readonly composer = viewChild.required(ComposerComponent);

  protected readonly agentName = AGENT_NAME;
  protected readonly description =
    'Describe the network you need. I create the hierarchy, route feeders along roads or draw them as ' +
    'connectivity-only diagrams, pick equipment from the library and validate the design. ' +
    'You can also add a photo of a site or a single-line diagram.';
  /** What the agent can do; picking one puts its opening words in the composer for the planner to finish. */
  protected readonly starters: Starter[] = [
    { title: 'Plan a new feeder', detail: 'Route an 11 kV feeder along roads with DTs, RMUs and ties, equipment picked from the library',
      prompt: 'Plan a new 11 kV feeder from ' },
    { title: 'Draw a connectivity-only feeder', detail: 'Build a schematic network without geography',
      prompt: 'Create a connectivity-only feeder from ' },
    { title: 'Set up the hierarchy', detail: 'Add circles, divisions, sub-divisions and substations with their locations',
      prompt: 'Add a substation ' },
    { title: 'Validate and fix a design', detail: 'Check a feeder against the planning rules, run load flow and apply fixes',
      prompt: 'Validate feeder ' },
    { title: 'Analyse existing networks', detail: 'List, compare and summarise feeders, or export them as .nahb',
      prompt: 'List feeders of ' },
    { title: 'Import a hand-drawn diagram', detail: 'Turn a photo or scan of a single-line diagram into a network',
      prompt: 'Read this single-line diagram and create the feeder' },
  ];

  protected readonly historyOpen = signal(false);
  protected readonly dragging = signal(false);
  protected readonly atBottom = signal(true);

  protected readonly title = computed(() => {
    const id = this.chat.threadId();
    return this.chat.threads().find((t) => t.id === id)?.title ?? this.chat.messages()[0]?.content.slice(0, 60) ?? '';
  });
  protected readonly lastAssistant = computed<ChatMessage | undefined>(() =>
    [...this.chat.messages()].reverse().find((m) => m.role === 'assistant'),
  );

  constructor() {
    // Follow the conversation while the user is at the bottom, including generative UI that renders
    // after its lazy chunk loads (outside change detection).
    const destroyRef = inject(DestroyRef);
    afterNextRender(() => {
      const el = this.scroller().nativeElement;
      let height = el.scrollHeight;
      const follow = new MutationObserver(() => {
        if (el.scrollHeight > height && this.atBottom()) el.scrollTop = el.scrollHeight;
        height = el.scrollHeight;
      });
      follow.observe(el, { childList: true, subtree: true, characterData: true });
      destroyRef.onDestroy(() => follow.disconnect());
    });
  }

  ngOnInit(): void {
    void this.chat.restore();
  }

  protected send(text: string): void {
    this.submit({ text, attachments: [] });
  }

  protected submit(message: ComposerSubmit): void {
    if (/^\/(new|clear-chat)\s*$/i.test(message.text)) {
      this.newChat(); // like Claude's /clear: a fresh conversation, nothing sent
      return;
    }
    this.atBottom.set(true);
    void this.chat.send(message.text, message.attachments).then(() => void this.chat.loadThreads());
    this.scrollToLatest();
  }

  protected startWith(prompt: string): void {
    this.composer().prefill(prompt);
  }

  protected newChat(): void {
    this.chat.newChat();
    this.historyOpen.set(false);
    this.composer().focus();
  }

  protected async openThread(id: string): Promise<void> {
    this.historyOpen.set(false);
    if (id !== this.chat.threadId()) await this.chat.open(id);
    this.scrollToLatest();
  }

  protected toggleHistory(): void {
    this.historyOpen.update((open) => !open);
  }

  protected onScroll(): void {
    const el = this.scroller().nativeElement;
    this.atBottom.set(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
  }

  protected scrollToLatest(): void {
    requestAnimationFrame(() => {
      const el = this.scroller().nativeElement;
      el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
    });
  }

  protected notify(text: string): void {
    this.store.notify(text, 'error');
  }

  // Drag and drop photos anywhere on the chat.
  protected onDragOver(event: DragEvent): void {
    if (!event.dataTransfer?.types.includes('Files')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    this.dragging.set(true);
  }

  protected onDragLeave(event: DragEvent): void {
    if (!(event.currentTarget as HTMLElement).contains(event.relatedTarget as Node | null)) this.dragging.set(false);
  }

  protected onDrop(event: DragEvent): void {
    if (!event.dataTransfer?.files.length) return;
    event.preventDefault();
    this.dragging.set(false);
    this.composer().addFiles(Array.from(event.dataTransfer.files));
  }
}
