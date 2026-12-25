import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';

import { Todo } from '../../../core/chat.service';
import { ChatStep } from '../../../core/models';
import { liveTurn } from '../../genui/chat-program';
import { GenUiMessageComponent } from '../../genui/genui-message.component';
import { DotMatrixLoaderComponent } from '../ui/dot-matrix-loader.component';

/**
 * The running turn, rendered with OpenUI (genui/chat-program.ts `liveTurn`): what the agent is doing with the
 * dot-matrix loader, its plan (to-do list) and the live steps, a specialist's steps under its delegation step.
 */
@Component({
  selector: 'app-message-loading',
  imports: [GenUiMessageComponent, DotMatrixLoaderComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @defer (on immediate) {
      <app-genui-message [programs]="programs()" />
    } @placeholder {
      <div class="activity">
        <app-dot-matrix-loader variant="compact" [size]="18" [label]="status() || 'Thinking'" />
        <span>{{ status() || 'Thinking' }}…</span>
      </div>
    }
  `,
  styles: `
    .activity { display: flex; align-items: center; gap: 10px; font-size: 13px; color: var(--muted); }
  `,
})
export class MessageLoadingComponent {
  readonly status = input('');
  readonly todos = input<Todo[]>([]);
  readonly steps = input<ChatStep[]>([]);
  protected readonly programs = computed(() => {
    const p = liveTurn(this.status(), this.todos(), this.steps());
    return p ? [p] : [];
  });
}
