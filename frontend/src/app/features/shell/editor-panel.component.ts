import { NgComponentOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, Type, computed, inject, input } from '@angular/core';
import { SldLibraryPopover, SldRightPanel } from 'ngx-sldeditor';

import { WorkspaceStore } from '../../core/workspace.store';

/**
 * One of the SLD editor's panels (library or properties), docked in the left drawer. Rendered with the editor's
 * injector so it works on the editor's store and context. A separate component so the drawer can load it with
 * `@defer`: the editor library stays out of the initial bundle.
 */
@Component({
  selector: 'app-editor-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [NgComponentOutlet],
  template: `
    @if (store.sldEditorInjector(); as injector) {
      <div class="ole-root editor-panel">
        <ng-container *ngComponentOutlet="component(); injector: injector; inputs: docked" />
      </div>
    }
  `,
  styles: `
    :host { flex: 1; min-height: 0; display: flex; flex-direction: column; }
    /* the editor's panels keep their own look (Tailwind, tokens on .ole-root) and fill the drawer */
    .editor-panel { flex: 1; min-height: 0; display: flex; flex-direction: column; background: #fff; }
    .editor-panel > * { flex: 1; min-height: 0; }
  `,
})
export class EditorPanelComponent {
  protected readonly store = inject(WorkspaceStore);
  readonly kind = input.required<'library' | 'properties'>();
  protected readonly docked = { docked: true };
  protected readonly component = computed<Type<unknown>>(() => (this.kind() === 'library' ? SldLibraryPopover : SldRightPanel));
}
