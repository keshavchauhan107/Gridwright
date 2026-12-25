/**
 * `<sld-export-menu>` — render the current diagram to SVG, PNG or DXF and
 * trigger a download. Port of the React original's
 * `components/ExportMenu.tsx`.
 *
 * Reads the InternalModel from the store so the file matches what the canvas
 * shows minus UI chrome (selection halos, terminal hit rects, etc.).
 * Exported alongside `SldFileMenu` for embedding apps; works outside
 * `<sld-editor>` too (wrap it in an `ole-root` element for the tokens).
 */

import { ChangeDetectionStrategy, Component, inject, input } from '@angular/core';
import { Download, FileBox, FileImage, FileType } from 'lucide';
import { downloadDxf } from '../../core/lib/export-dxf';
import { downloadPng, downloadSvg } from '../../core/lib/export-image';
import { SldI18n } from '../i18n/i18n.service';
import { SldIconDirective } from '../shared/icon.component';
import { buttonVariants } from '../shared/cn';
import { injectEditorStore } from '../store/store-signal';
import { createPopover } from './popover';

type ExportKind = 'svg' | 'png' | 'dxf';

@Component({
  selector: 'sld-export-menu',
  imports: [SldIconDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  // The original's `<div ref={ref} className="relative">`.
  host: { class: 'relative block' },
  template: `
    <button
      type="button"
      [class]="triggerClass"
      aria-haspopup="menu"
      [attr.aria-expanded]="menu.isOpen('export')"
      (click)="menu.toggle('export')"
    >
      <svg [sldIcon]="Download"></svg>
      {{ i18n.t('topbar.export.label') }}
    </button>
    @if (menu.isOpen('export')) {
      <div
        role="menu"
        [class]="placement() === 'above'
          ? 'ole-glass absolute left-0 bottom-full mb-2 min-w-40 rounded-md border border-border p-1 shadow-md'
          : 'ole-glass absolute left-0 top-full mt-1.5 min-w-40 rounded-md border border-border p-1 shadow-md'"
      >
        <button type="button" role="menuitem" (click)="exportAs('svg')" class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4">
          <svg [sldIcon]="FileType"></svg>
          <span class="flex-1">SVG</span>
        </button>
        <button type="button" role="menuitem" (click)="exportAs('png')" class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4">
          <svg [sldIcon]="FileImage"></svg>
          <span class="flex-1">PNG (2×)</span>
        </button>
        <button type="button" role="menuitem" (click)="exportAs('dxf')" class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4">
          <svg [sldIcon]="FileBox"></svg>
          <span class="flex-1">DXF</span>
        </button>
      </div>
    }
  `,
})
export class SldExportMenu {
  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  protected readonly menu = createPopover<'export'>();
  /** Where the menu opens: below the button (top bar) or above it (in the bottom toolbar). ngx-sldeditor addition. */
  readonly placement = input<'below' | 'above'>('below');

  protected readonly triggerClass = buttonVariants('ghost', 'sm', 'gap-1.5');
  protected readonly Download = Download;
  protected readonly FileType = FileType;
  protected readonly FileImage = FileImage;
  protected readonly FileBox = FileBox;

  protected exportAs(kind: ExportKind): void {
    this.menu.close();
    const { internal, diagram, fileSession } = this.store.getState();
    const baseName =
      fileSession?.name?.replace(/\.json$/i, '') ?? diagram.meta?.title ?? 'diagram';
    const opts = {
      title: diagram.meta?.title,
      labelMode: diagram.meta?.labelMode,
      labelFontSize: diagram.meta?.labelFontSize,
      annotations: diagram.annotations,
    };
    if (kind === 'svg') downloadSvg(internal, `${baseName}.svg`, opts);
    else if (kind === 'png')
      // the PNG carries its diagram, so the platform reads it back exactly (png-embed.ts)
      downloadPng(internal, `${baseName}.png`, { ...opts, scale: 2, diagram }).catch((err) => {
        console.error(err);
        alert(this.i18n.t('topbar.export.pngFailed', { err: (err as Error).message }));
      });
    else
      downloadDxf(internal, `${baseName}.dxf`, opts).catch((err) => {
        console.error(err);
        alert(this.i18n.t('topbar.export.dxfFailed', { err: (err as Error).message }));
      });
  }
}
