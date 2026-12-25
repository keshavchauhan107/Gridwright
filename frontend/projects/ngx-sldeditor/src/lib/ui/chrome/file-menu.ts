/**
 * `<sld-file-menu>` — New / Open / Save / Save As, plus ⌘O / ⌘S / ⌘⇧S keyboard
 * shortcuts. Port of the React original's `components/FileMenu.tsx`.
 *
 * Renders as a dropdown button. Self-contained: reads/writes the editor store
 * directly and prompts the OS file picker (FS Access API where available,
 * hidden input fallback otherwise).
 *
 * Exported from the library so that embedding apps that want a "local file"
 * mode without backend can drop it into their own toolbar — it works outside
 * `<sld-editor>` too (the editor context is optional). Outside the editor,
 * wrap it in an element carrying `ole-root` so it picks up the design tokens.
 */

import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  computed,
  inject,
} from '@angular/core';
import { FilePlus, FolderOpen, Save } from 'lucide';
import { fitToContentSoon } from '../../core/canvas/fit-to-content';
import { openDiagram, saveDiagram } from '../../core/lib/file-io';
import { SldI18n } from '../i18n/i18n.service';
import { SldIconDirective } from '../shared/icon.component';
import { buttonVariants } from '../shared/cn';
import { injectEditorStore, select } from '../store/store-signal';
import { createPopover } from './popover';

@Component({
  selector: 'sld-file-menu',
  imports: [SldIconDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  // The original's `<div ref={ref} className="relative">`.
  host: { class: 'relative block' },
  template: `
    <button
      type="button"
      [class]="triggerClass"
      aria-haspopup="menu"
      [attr.aria-expanded]="menu.isOpen('file')"
      (click)="menu.toggle('file')"
    >
      <svg [sldIcon]="FolderOpen"></svg>
      {{ i18n.t('topbar.file.label') }}
    </button>
    @if (menu.isOpen('file')) {
      <div
        role="menu"
        class="ole-glass absolute left-0 top-full mt-1.5 min-w-44 rounded-md border border-border p-1 shadow-md"
      >
        <div class="border-b border-border px-2 pb-1.5 pt-1 text-xs text-muted-foreground">
          {{ fileLabel() }}
        </div>
        <button type="button" role="menuitem" (click)="run(onNew)" class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4">
          <svg [sldIcon]="FilePlus"></svg>
          <span class="flex-1">{{ i18n.t('topbar.file.new') }}</span>
        </button>
        <button type="button" role="menuitem" (click)="run(onOpen)" class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4">
          <svg [sldIcon]="FolderOpen"></svg>
          <span class="flex-1">{{ i18n.t('topbar.file.open') }}</span>
          <span class="text-xs tabular-nums text-muted-foreground">⌘O</span>
        </button>
        <button type="button" role="menuitem" (click)="run(onSave)" class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4">
          <svg [sldIcon]="Save"></svg>
          <span class="flex-1">{{ i18n.t('topbar.file.save') }}</span>
          <span class="text-xs tabular-nums text-muted-foreground">⌘S</span>
        </button>
        <button type="button" role="menuitem" (click)="run(onSaveAs)" class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4">
          <svg [sldIcon]="Save"></svg>
          <span class="flex-1">{{ i18n.t('topbar.file.saveAs') }}</span>
          <span class="text-xs tabular-nums text-muted-foreground">⌘⇧S</span>
        </button>
      </div>
    }
  `,
})
export class SldFileMenu {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  protected readonly menu = createPopover<'file'>();

  protected readonly triggerClass = buttonVariants('ghost', 'sm', 'gap-1.5');
  protected readonly FolderOpen = FolderOpen;
  protected readonly FilePlus = FilePlus;
  protected readonly Save = Save;

  private readonly fileSession = select((s) => s.fileSession);
  protected readonly fileLabel = computed(
    () => this.fileSession()?.name ?? this.i18n.t('common.unnamed'),
  );

  constructor() {
    const handler = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      const k = e.key.toLowerCase();
      if (k === 'o') {
        e.preventDefault();
        void this.onOpen();
      } else if (k === 's') {
        e.preventDefault();
        if (e.shiftKey) void this.onSaveAs();
        else void this.onSave();
      }
    };
    window.addEventListener('keydown', handler);
    inject(DestroyRef).onDestroy(() => window.removeEventListener('keydown', handler));
  }

  protected run(action: () => unknown): void {
    this.menu.close();
    void action();
  }

  protected readonly onNew = (): void => {
    const { diagram } = this.store.getState();
    if (diagram.elements.length > 0) {
      const ok = confirm(this.i18n.t('topbar.file.newConfirm'));
      if (!ok) return;
    }
    this.store.getState().setDiagram({ version: '1', elements: [] });
    this.store.getState().setFileSession(null);
  };

  protected readonly onOpen = async (): Promise<void> => {
    try {
      const result = await openDiagram();
      if (result) {
        this.store.getState().loadDiagramFromFile(result.diagram, result.session);
        fitToContentSoon();
      }
    } catch (e) {
      alert(this.i18n.t('topbar.file.openFailed', { err: (e as Error).message }));
    }
  };

  protected readonly onSave = async (): Promise<void> => {
    try {
      const { diagram, fileSession } = this.store.getState();
      const session = await saveDiagram(diagram, fileSession);
      if (session) this.store.getState().setFileSession(session);
    } catch (e) {
      alert(this.i18n.t('topbar.file.saveFailed', { err: (e as Error).message }));
    }
  };

  protected readonly onSaveAs = async (): Promise<void> => {
    try {
      const { diagram, fileSession } = this.store.getState();
      const session = await saveDiagram(diagram, fileSession, { saveAs: true });
      if (session) this.store.getState().setFileSession(session);
    } catch (e) {
      alert(this.i18n.t('topbar.file.saveFailed', { err: (e as Error).message }));
    }
  };
}
