import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { PendingAction } from '../../../core/models';

/** A destructive action the agent wants to run, waiting for the user's decision (human in the loop). */
@Component({
  selector: 'app-approval-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { role: 'alert' },
  template: `
    <strong>Approval needed</strong>
    <p>{{ action().description }}</p>
    <div>
      <button type="button" class="approve" (click)="decide.emit(true)">Approve</button>
      <button type="button" (click)="decide.emit(false)">Cancel</button>
    </div>
  `,
  styles: `
    :host { display: block; border: 1px solid #ffd8a8; background: #fff9f0; border-radius: 12px; padding: 10px 12px; font-size: 13px; }
    p { margin: 4px 0 10px; line-height: 1.45; }
    div { display: flex; gap: 6px; }
    button { border: 1px solid var(--line); background: #fff; border-radius: 8px; padding: 5px 14px; font: inherit; cursor: pointer; }
    .approve { border-color: var(--danger); background: var(--danger); color: #fff; }
  `,
})
export class ApprovalCardComponent {
  readonly action = input.required<PendingAction>();
  readonly decide = output<boolean>();
}
