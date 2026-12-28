// OpenUI components for the chat shell: every part of an assistant message (steps, answer text, follow-ups,
// footer) and of the running turn (activity, plan, live steps) renders through OpenUI with these. The programs
// are built in the browser from the message fields (chat-program.ts); library.ts registers the components.
import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, Directive, computed, input, signal } from '@angular/core';
import { OpenUiRenderNodeComponent, injectOpenUiContext, injectTriggerAction } from '@openuidev/angular-lang';
import { z } from 'zod';

import { DotMatrixLoaderComponent } from '../chat/ui/dot-matrix-loader.component';
import { MarkdownPipe } from '../chat/ui/markdown.pipe';
import { CHAT_SCHEMAS, ChatComponentName, stepSchema } from './schema';
import { UsagePanelComponent } from './usage-panel.component';

/** Action type of a follow-up chip; the assistant message turns it into its followUp output. */
export const FOLLOW_UP = 'follow_up';
/** Output lines shown before "N more lines". */
const OUT_LINES = 6;
/** Steps a finished turn shows open; longer timelines start collapsed. */
const OPEN_STEPS = 6;

type Props<N extends ChatComponentName> = z.infer<(typeof CHAT_SCHEMAS)[N]['props']>;
type Step = z.infer<typeof stepSchema>;

@Directive()
abstract class ChatUiBase<N extends ChatComponentName> {
  readonly props = input<Props<N> | null>(null);
  readonly renderNode = input<unknown>(null);
  readonly statementId = input<string | undefined>(undefined);
}

@Component({
  selector: 'gp-ui-message',
  imports: [OpenUiRenderNodeComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<div class="gp-message"><openui-render-node [value]="props()?.children" [library]="ctx.library" [context]="ctx" /></div>`,
})
export class MessageComponent extends ChatUiBase<'Message'> {
  protected readonly ctx = injectOpenUiContext();
}

@Component({
  selector: 'gp-ui-text',
  imports: [MarkdownPipe],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<div class="gp-text" [innerHTML]="props()?.markdown ?? '' | markdown"></div>`,
})
export class TextComponent extends ChatUiBase<'Text'> {}

/**
 * The tool calls of a turn, like Claude Code: a status mark, a type tag and a one-line title per step; a click opens
 * a box with the arguments (IN) and the result (OUT, "N more lines" past six). A specialist's steps sit under its
 * delegation step. A running turn shows each step's live progress lines.
 */
@Component({
  selector: 'gp-ui-steps',
  imports: [NgTemplateOutlet],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <ng-template #list let-items let-prefix="prefix">
      <ol class="gp-steps" [class.nested]="prefix !== ''">
        @for (s of items; track $index) {
          @let key = prefix + $index;
          @let isOpen = open(key, s);
          <li [class]="s.status" [class.thinking]="s.kind === 'Thinking'">
            <button type="button" class="head" [class.static]="!hasBody(s)" [attr.aria-expanded]="hasBody(s) ? isOpen : null"
                    (click)="hasBody(s) && toggle(key, s)">
              <span class="mark" aria-hidden="true"></span>
              <span class="kind">{{ s.kind }}</span>
              <span class="title" [title]="s.title">{{ s.title }}</span>
              @if (s.agent) { <span class="agent">{{ s.agent }}</span> }
              @if (hasBody(s)) { <svg class="chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg> }
            </button>
            @if (!isOpen && s.why?.length && s.kind !== 'Thinking') {
              <div class="why" [title]="s.why!.join(' ')">{{ s.why![0] }}</div>
            }
            @if (!isOpen) {
              @if (live() && s.status === 'running' && s.output?.length) {
                <ul class="progress">
                  @for (line of s.output!.slice(-3); track $index) { <li [class.now]="$last">{{ line }}</li> }
                </ul>
              } @else if (s.summary) {
                <div class="summary" [class.err]="s.status === 'error'">{{ s.summary }}</div>
              }
            } @else {
              <div class="box">
                @if (s.why?.length) {
                  <div class="row"><span class="lbl">WHY</span><pre class="why-text">{{ s.why!.join('\\n') }}</pre></div>
                }
                @if (s.input?.length) {
                  <div class="row"><span class="lbl">IN</span><pre>{{ s.input!.join('\\n') }}</pre></div>
                }
                @if (s.output?.length) {
                  @let all = full().has(key);
                  <div class="row"><span class="lbl">OUT</span>
                    <pre [class.err]="s.status === 'error'">{{ (all ? s.output! : s.output!.slice(0, outLines)).join('\\n') }}</pre>
                  </div>
                  @if (!all && s.output!.length > outLines) {
                    <button type="button" class="more" (click)="showAll(key)">{{ s.output!.length - outLines }} more line{{ s.output!.length - outLines > 1 ? 's' : '' }}</button>
                  }
                }
              </div>
            }
            @if (s.steps?.length) {
              <ng-container *ngTemplateOutlet="list; context: { $implicit: s.steps, prefix: key + '.' }" />
            }
          </li>
        }
      </ol>
    </ng-template>

    @if (live() || items().length <= openSteps) {
      <ng-container *ngTemplateOutlet="list; context: { $implicit: items(), prefix: '' }" />
    } @else {
      <details class="gp-steps-group" [open]="groupOpen()" (toggle)="groupOpen.set($any($event.target).open)">
        <summary><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>{{ count() }} steps</summary>
        @if (groupOpen()) {
          <ng-container *ngTemplateOutlet="list; context: { $implicit: items(), prefix: '' }" />
        }
      </details>
    }
  `,
})
export class StepsComponent extends ChatUiBase<'Steps'> {
  protected readonly outLines = OUT_LINES;
  protected readonly openSteps = OPEN_STEPS;
  protected readonly items = computed<Step[]>(() => this.props()?.items ?? []);
  protected readonly live = computed(() => !!this.props()?.live);
  protected readonly count = computed(() => this.items().reduce((n, s) => n + 1 + (s.steps?.length ?? 0), 0));
  protected readonly groupOpen = signal(false);
  /** Steps the user opened or closed (key: index path, e.g. "2" or "2.0"); errors start open. */
  private readonly toggled = signal<ReadonlyMap<string, boolean>>(new Map());
  protected readonly full = signal<ReadonlySet<string>>(new Set());

  protected hasBody(s: Step): boolean {
    return !!(s.why?.length || s.input?.length || s.output?.length);
  }
  protected open(key: string, s: Step): boolean {
    return this.toggled().get(key) ?? (s.status === 'error' && this.hasBody(s));
  }
  protected toggle(key: string, s: Step): void {
    const next = new Map(this.toggled());
    next.set(key, !this.open(key, s));
    this.toggled.set(next);
  }
  protected showAll(key: string): void {
    this.full.set(new Set([...this.full(), key]));
  }
}

@Component({
  selector: 'gp-ui-follow-ups',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="gp-follow-ups">
      @for (s of props()?.items ?? []; track s) { <button type="button" (click)="send(s)">{{ s }}</button> }
    </div>
  `,
})
export class FollowUpsComponent extends ChatUiBase<'FollowUps'> {
  private readonly trigger = injectTriggerAction();
  protected send(text: string): void {
    void this.trigger(text, undefined, { type: FOLLOW_UP, params: { text } });
  }
}

@Component({
  selector: 'gp-ui-meta',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="gp-meta" data-testid="answer-meta">
      @if (props()?.time) { <span title="Time to answer">{{ props()?.time }}</span> }
      @if (props()?.time && props()?.model) { <span>·</span> }
      @if (props()?.model) { <span [title]="props()?.modelId ?? ''">{{ props()?.model }}</span> }
    </div>
  `,
})
export class MetaComponent extends ChatUiBase<'Meta'> {}

@Component({
  selector: 'gp-ui-todos',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `<ul class="gp-todos">@for (t of props()?.items ?? []; track $index) { <li [class]="t.status">{{ t.task }}</li> }</ul>`,
})
export class TodosComponent extends ChatUiBase<'Todos'> {}

@Component({
  selector: 'gp-ui-activity',
  imports: [DotMatrixLoaderComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="gp-activity">
      <app-dot-matrix-loader variant="compact" [size]="18" [label]="props()?.text ?? 'Thinking'" />
      <span>{{ props()?.text ?? 'Thinking' }}…</span>
    </div>
  `,
})
export class ActivityComponent extends ChatUiBase<'Activity'> {}

export const CHAT_COMPONENTS: Record<ChatComponentName, unknown> = {
  Message: MessageComponent,
  Text: TextComponent,
  Steps: StepsComponent,
  FollowUps: FollowUpsComponent,
  Meta: MetaComponent,
  Todos: TodosComponent,
  Activity: ActivityComponent,
  UsagePanel: UsagePanelComponent,
};
