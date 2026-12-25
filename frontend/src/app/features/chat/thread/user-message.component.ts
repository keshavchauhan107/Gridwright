import { ChangeDetectionStrategy, Component, input } from '@angular/core';

import { ChatMessage } from '../../../core/models';

/** A user turn: photos as a thumbnail strip above the text bubble. */
@Component({
  selector: 'app-user-message',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (message().attachments?.length) {
      <div class="photos">
        @for (a of message().attachments; track a.id) {
          <a [href]="a.url" target="_blank" rel="noopener" [title]="a.name"><img [src]="a.url" [alt]="a.name" loading="lazy" /></a>
        }
      </div>
    }
    @if (message().content) {
      <div class="bubble">{{ message().content }}</div>
    }
  `,
  styles: `
    :host { display: flex; flex-direction: column; align-items: flex-end; gap: 6px; }
    .photos { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 6px; max-width: 85%; }
    .photos a { display: block; border-radius: 10px; overflow: hidden; border: 1px solid var(--line); }
    .photos img { display: block; width: 96px; height: 96px; object-fit: cover; background: var(--surface-2); }
    .photos a:only-child img { width: auto; height: auto; min-width: 96px; min-height: 96px; max-width: 240px; max-height: 200px; }
    .bubble { background: var(--brand); color: #fff; padding: 9px 16px; border-radius: 16px 16px 4px 16px; font-size: 14px;
      line-height: 1.45; max-width: 85%; white-space: pre-wrap; overflow-wrap: anywhere; }
  `,
})
export class UserMessageComponent {
  readonly message = input.required<ChatMessage>();
}
