import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';
import { ActionEvent, OpenUiRendererComponent } from '@openuidev/angular-lang';

import { gridLibrary } from './library';

/**
 * Renders the generative UI programs of one assistant message. Used only inside an @defer block, so
 * OpenUI and zod load in a lazy chunk the first time an answer carries UI.
 */
@Component({
  selector: 'app-genui-message',
  imports: [OpenUiRendererComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @for (program of programs(); track $index) {
      <openui-renderer class="gp-genui" [response]="program" [library]="library" [isStreaming]="false" (action)="action.emit($event)" />
    }
  `,
})
export class GenUiMessageComponent {
  readonly programs = input.required<string[]>();
  readonly action = output<ActionEvent>();
  protected readonly library = gridLibrary;
}
