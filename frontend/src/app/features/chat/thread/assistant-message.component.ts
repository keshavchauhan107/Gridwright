import { ChangeDetectionStrategy, Component, computed, input, output } from '@angular/core';
import type { ActionEvent } from '@openuidev/angular-lang';

import { ChatMessage } from '../../../core/models';
import { FOLLOW_UP } from '../../genui/chat-library';
import { answerHead, answerTail } from '../../genui/chat-program';
import { GenUiMessageComponent } from '../../genui/genui-message.component';
import { prettyModel } from '../composer/model-menu.component';
import { MarkdownPipe } from '../ui/markdown.pipe';

const PROVIDER_NAMES: Record<string, string> = { local: 'Local server', gemini: 'Gemini', openrouter: 'OpenRouter', huggingface: 'Hugging Face' };

/**
 * An assistant turn, rendered entirely with OpenUI: its steps (Claude Code style) and the answer text, then the
 * cards the server built, then the built-in-planner note, the footer and, on the latest answer, follow-ups. The
 * browser writes the programs for the steps, text and footer from the message fields (genui/chat-program.ts).
 */
@Component({
  selector: 'app-assistant-message',
  imports: [GenUiMessageComponent, MarkdownPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @defer (on immediate) {
      <app-genui-message [programs]="programs()" (action)="onAction($event)" />
    } @placeholder {
      <div class="placeholder" [innerHTML]="message().content | markdown"></div>
    }
  `,
  styles: `
    :host { display: flex; flex-direction: column; }
    .placeholder { font-size: 14px; line-height: 1.55; overflow-wrap: anywhere; }
  `,
})
export class AssistantMessageComponent {
  readonly message = input.required<ChatMessage>();
  readonly showFollowUps = input(false);
  readonly followUp = output<string>();
  readonly uiAction = output<ActionEvent>();
  /** Footer: time to answer and the model that answered; a note when the built-in planner had to answer. */
  protected readonly meta = computed(() => {
    const m = this.message();
    if (m.duration_ms == null && !m.model) return null;
    const ms = m.duration_ms ?? 0;
    const time = m.duration_ms == null ? '' : ms < 1000 ? `${ms} ms` : ms < 60000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`;
    const planner = m.model === 'planner';
    const [provider, model] = (m.model ?? '').split('::');
    const label = planner ? 'Built-in planner' : model ? `${prettyModel(model).name} · ${PROVIDER_NAMES[provider] ?? provider}` : '';
    return { time, model: label, modelId: m.model ?? '', planner, why: m.fallback ?? '' };
  });

  /** Steps + text, the server's cards, then note + footer + follow-ups; every part an OpenUI program. */
  protected readonly programs = computed(() => {
    const m = this.message();
    const meta = this.meta();
    const parts = {
      steps: m.steps,
      text: m.content,
      fallback: meta?.planner && meta.why ? meta.why : null,
      meta,
      followUps: this.showFollowUps() ? m.suggestions : [],
    };
    return [answerHead(parts), ...(m.ui ?? []), answerTail(parts)].filter((p): p is string => !!p);
  });

  protected onAction(event: ActionEvent): void {
    const text = event.params?.['text'];
    if (event.type === FOLLOW_UP && typeof text === 'string') this.followUp.emit(text);
    else this.uiAction.emit(event);
  }
}
