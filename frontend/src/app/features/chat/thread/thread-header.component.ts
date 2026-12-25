import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { IconComponent } from '../ui/icon.component';

/** OpenUI ThreadHeader: history toggle, agent name with the conversation title, and the new-chat button. */
@Component({
  selector: 'app-thread-header',
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <button type="button" class="icon" aria-label="Chat history" title="Chat history" [attr.aria-expanded]="historyOpen()" (click)="toggleHistory.emit()">
      <app-icon name="menu" />
    </button>
    <div class="name">
      <strong>{{ agentName() }}</strong>
      @if (title()) { <span [title]="title()">{{ title() }}</span> }
    </div>
    <button type="button" class="icon" aria-label="New chat" title="New chat" (click)="newChat.emit()"><app-icon name="plus" /></button>
    <button type="button" class="icon" aria-label="Hide the assistant" title="Hide the assistant (full-screen map)" (click)="collapse.emit()"><app-icon name="collapse" /></button>
  `,
  styles: `
    :host { display: flex; align-items: center; gap: 6px; padding: 8px 10px; border-bottom: 1px solid var(--line); }
    .name { flex: 1; min-width: 0; display: flex; flex-direction: column; line-height: 1.25; }
    strong { font-size: 14px; }
    span { font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .icon { border: 0; background: none; color: var(--muted); font-size: 17px; padding: 7px; border-radius: 8px; cursor: pointer; display: inline-flex; }
    .icon:hover, .icon[aria-expanded='true'] { background: var(--surface-2); color: var(--text); }
  `,
})
export class ThreadHeaderComponent {
  readonly agentName = input.required<string>();
  readonly title = input<string>('');
  readonly historyOpen = input(false);
  readonly toggleHistory = output<void>();
  readonly newChat = output<void>();
  readonly collapse = output<void>();
}
