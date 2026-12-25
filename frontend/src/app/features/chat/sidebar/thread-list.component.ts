import { ChangeDetectionStrategy, Component, OnInit, computed, inject, output } from '@angular/core';

import { ChatService } from '../../../core/chat.service';
import { ThreadSummary } from '../../../core/models';
import { IconComponent } from '../ui/icon.component';

interface Group {
  label: string;
  threads: ThreadSummary[];
}

const DAY = 86_400_000;

/** OpenUI ThreadList: saved conversations grouped by age, with a skeleton while loading and delete per row. */
@Component({
  selector: 'app-thread-list',
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (chat.threadsLoading() && !chat.threads().length) {
      <div class="skeleton" role="status" aria-label="Loading chats">
        <i style="width: 48px"></i>
        @for (w of skeleton; track $index) { <i [style.width]="w"></i> }
      </div>
    } @else {
      @for (group of groups(); track group.label) {
        <h3>{{ group.label }}</h3>
        @for (t of group.threads; track t.id) {
          <div class="row" [class.selected]="t.id === chat.threadId()">
            <button type="button" class="title" [title]="t.title" (click)="selected.emit(t.id)">{{ t.title }}</button>
            <button type="button" class="delete" aria-label="Delete chat" title="Delete chat" (click)="remove(t)">
              <app-icon name="trash" />
            </button>
          </div>
        }
      } @empty {
        <p class="empty">No saved chats yet. Each conversation is saved automatically.</p>
      }
    }
  `,
  styles: `
    :host { display: flex; flex-direction: column; gap: 2px; overflow-y: auto; padding: 4px 8px 12px; }
    h3 { margin: 10px 8px 4px; font-size: 11px; font-weight: 600; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }
    .row { display: flex; align-items: center; border-radius: 8px; }
    .row:hover, .row.selected { background: var(--surface-2); }
    .row.selected .title { font-weight: 600; }
    .title { flex: 1; min-width: 0; text-align: left; border: 0; background: none; padding: 8px; font: inherit; font-size: 13px;
      color: inherit; cursor: pointer; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .delete { border: 0; background: none; color: var(--muted); padding: 6px 8px; cursor: pointer; font-size: 14px; opacity: 0; border-radius: 6px; }
    .row:hover .delete, .delete:focus-visible { opacity: 1; }
    .delete:hover { color: var(--danger); }
    .empty { margin: 12px 8px; font-size: 13px; color: var(--muted); line-height: 1.5; }
    .skeleton { display: flex; flex-direction: column; gap: 12px; padding: 10px 8px; }
    .skeleton i { display: block; height: 13px; border-radius: 4px; background: linear-gradient(90deg, var(--surface-2), #e9edf0, var(--surface-2));
      background-size: 200% 100%; animation: shimmer 1.2s linear infinite; }
    @keyframes shimmer { to { background-position: -200% 0; } }
  `,
})
export class ThreadListComponent implements OnInit {
  protected readonly chat = inject(ChatService);
  readonly selected = output<string>();
  protected readonly skeleton = ['78%', '62%', '86%', '70%'];

  protected readonly groups = computed<Group[]>(() => {
    const today = new Date().setHours(0, 0, 0, 0);
    const buckets: Group[] = [
      { label: 'Today', threads: [] },
      { label: 'Yesterday', threads: [] },
      { label: 'Previous 7 days', threads: [] },
      { label: 'Older', threads: [] },
    ];
    for (const t of this.chat.threads()) {
      const at = new Date(t.updated_at).getTime();
      const index = at >= today ? 0 : at >= today - DAY ? 1 : at >= today - 7 * DAY ? 2 : 3;
      buckets[index].threads.push(t);
    }
    return buckets.filter((g) => g.threads.length);
  });

  ngOnInit(): void {
    void this.chat.loadThreads();
  }

  protected remove(thread: ThreadSummary): void {
    if (confirm(`Delete "${thread.title}"? This cannot be undone.`)) void this.chat.deleteThread(thread.id);
  }
}
