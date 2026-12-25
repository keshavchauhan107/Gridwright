import { ChangeDetectionStrategy, Component, output } from '@angular/core';

import { IconComponent } from '../ui/icon.component';
import { ThreadListComponent } from './thread-list.component';

/** OpenUI Sidebar: header, new-chat button and the thread list, shown as a drawer over the chat. */
@Component({
  selector: 'app-chat-sidebar',
  imports: [IconComponent, ThreadListComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { role: 'dialog', 'aria-label': 'Chat history', '(keydown.escape)': 'closed.emit()' },
  template: `
    <header>
      <strong>Chats</strong>
      <button type="button" class="icon" aria-label="Close chat history" (click)="closed.emit()"><app-icon name="x" /></button>
    </header>
    <button type="button" class="new" (click)="newChat.emit()"><app-icon name="plus" /> New chat</button>
    <app-thread-list (selected)="selected.emit($event)" />
  `,
  styles: `
    :host { display: flex; flex-direction: column; min-height: 0; background: #fff; border-right: 1px solid var(--line);
      box-shadow: 8px 0 24px rgba(20, 30, 40, .12); animation: slide-in .16s ease-out; }
    header { display: flex; align-items: center; justify-content: space-between; padding: 12px 12px 8px 16px; font-size: 14px; }
    .icon { border: 0; background: none; color: var(--muted); font-size: 16px; padding: 6px; border-radius: 6px; cursor: pointer; display: inline-flex; }
    .icon:hover { background: var(--surface-2); color: var(--text); }
    .new { display: flex; align-items: center; gap: 8px; margin: 0 12px 6px; padding: 8px 12px; border: 1px solid var(--line);
      border-radius: 8px; background: #fff; font: inherit; font-size: 13px; font-weight: 500; cursor: pointer; color: var(--text); }
    .new:hover { background: var(--surface-2); }
    app-thread-list { flex: 1; min-height: 0; }
    @keyframes slide-in { from { transform: translateX(-12px); opacity: 0; } }
    @media (prefers-reduced-motion: reduce) { :host { animation: none; } }
  `,
})
export class ChatSidebarComponent {
  readonly selected = output<string>();
  readonly newChat = output<void>();
  readonly closed = output<void>();
}
