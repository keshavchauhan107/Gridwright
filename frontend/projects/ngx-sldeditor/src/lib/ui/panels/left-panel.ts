/**
 * Port of the React original's `components/LeftPanel.tsx`: the outline
 * (element tree) at the left end of the bottom row — a collapsed "Outline"
 * tab, or the open panel. Open/closed lives in `usePanels.outlineOpen`
 * (persisted).
 *
 * In the dense bottom row the collapsed tab is replaced by an outline button
 * embedded in the floating toolbar; the panel itself still lives here but
 * becomes a full-width bottom sheet anchored just above that bar.
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  input,
  output,
} from '@angular/core';
import { ListTree, PanelBottomClose } from 'lucide';
import { atLeast } from '../../core/hooks/editor-tier';
import { barAtLeast } from '../../core/hooks/bottom-bar';
import { usePanels } from '../../core/hooks/use-panels';
import type { LibraryEntry } from '../../core/model';
import { SldEditorContext } from '../editor/editor-context';
import { SldReportBarWidth } from '../editor/report-bar-width.directive';
import { SldI18n } from '../i18n/i18n.service';
import { cn } from '../shared/cn';
import { SldIconDirective } from '../shared/icon.component';
import { SvgContentDirective } from '../shared/svg-content.directive';
import { fromStore, injectEditorStore, select } from '../store/store-signal';

interface OutlineRowVm {
  id: string;
  name: string;
  title: string;
  lib: LibraryEntry | undefined;
  selected: boolean;
}

@Component({
  selector: 'sld-outline-panel',
  imports: [SldIconDirective, SvgContentDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { style: 'display: contents' },
  template: `
    <!-- Use height (not max-height) so the panel always reserves space, even
         when content is short. In sheet mode it sizes by the parent's
         left/right anchor — we just cap the height so the canvas above stays
         visible. -->
    <aside [class]="asideCls()" [style.height]="height()">
      <button
        type="button"
        [attr.aria-label]="i18n.t('outline.collapseAria')"
        [attr.title]="i18n.t('outline.collapse')"
        class="flex items-center gap-1.5 border-b border-border/40 px-3 py-2 text-left transition-colors hover:bg-muted/40"
        (click)="closed.emit()"
      >
        <span class="flex-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          {{ i18n.t('outline.title') }}
        </span>
        @if (!dense()) {
          <span class="rounded bg-muted/50 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-muted-foreground/80">
            {{ rows().length }}
          </span>
        }
        <svg [sldIcon]="PanelBottomClose" class="size-3.5 text-muted-foreground"></svg>
      </button>
      <div class="flex-1 overflow-y-auto px-2 pb-2">
        @if (rows().length === 0) {
          <p class="px-2 py-2 text-xs italic text-muted-foreground">
            {{ i18n.t('outline.empty') }}
          </p>
        } @else {
          <ul class="space-y-px">
            @for (r of rows(); track r.id) {
              <li
                class="group flex cursor-pointer items-center gap-2 rounded-md px-2 py-1 hover:bg-accent data-[selected=true]:bg-[color-mix(in_oklch,var(--selection)_18%,transparent)]"
                [attr.title]="r.title"
                [attr.data-element-id]="r.id"
                [attr.data-selected]="r.selected ? 'true' : null"
                (click)="onRowClick($event, r.id)"
              >
                <div class="flex h-4 w-6 shrink-0 items-center justify-center">
                  @if (r.lib; as lib) {
                    <svg
                      [attr.viewBox]="lib.viewBox"
                      class="ole-symbol size-full"
                      preserveAspectRatio="xMidYMid meet"
                      [sldSvgContent]="lib.svg"
                    ></svg>
                  }
                </div>
                <span class="flex-1 truncate text-xs text-foreground/90 group-hover:text-accent-foreground">
                  {{ r.name }}
                </span>
                @if (showId()) {
                  <span class="font-mono text-[10px] text-muted-foreground/80">
                    {{ r.id }}
                  </span>
                }
              </li>
            }
          </ul>
        }
      </div>
    </aside>
  `,
})
export class SldOutlinePanel {
  readonly sheet = input<boolean>(false);
  readonly closed = output<void>();

  protected readonly i18n = inject(SldI18n);
  private readonly ctx = inject(SldEditorContext);
  private readonly store = injectEditorStore();
  protected readonly PanelBottomClose = PanelBottomClose;

  private readonly elements = select((s) => s.diagram.elements);
  // Document-aware: a custom kind has no entry in the shipped index.
  private readonly library = select((s) => s.internal.library);
  private readonly selection = select((s) => s.selection);
  private readonly libraryOpen = select((s) => s.activeTool === 'place');

  private readonly compact = computed(() => atLeast(this.ctx.tier(), 'compact'));
  protected readonly dense = computed(() => atLeast(this.ctx.tier(), 'dense'));
  protected readonly showId = computed(() => !this.compact());

  protected readonly height = computed(() =>
    this.sheet()
      ? 'min(50vh, calc(100vh - 9rem))'
      : this.libraryOpen()
        ? 'min(40vh, calc(100vh - 200px))'
        : 'min(70vh, calc(100vh - 100px))',
  );
  protected readonly asideCls = computed(() =>
    cn(
      'ole-glass flex flex-col overflow-hidden rounded-2xl border border-border shadow-sm',
      this.sheet() ? 'w-full' : this.compact() ? 'w-52' : 'w-64',
    ),
  );

  protected readonly rows = computed<OutlineRowVm[]>(() => {
    const lib = this.library();
    const sel = new Set(this.selection());
    return this.elements().map((el) => ({
      id: el.id,
      name: el.name ?? el.id,
      title: el.note ?? `${el.name ?? el.id} (${el.kind})`,
      lib: lib.get(el.kind),
      selected: sel.has(el.id),
    }));
  });

  protected onRowClick(e: MouseEvent, id: string): void {
    const st = this.store.getState();
    if (e.shiftKey || e.metaKey || e.ctrlKey) st.toggleInSelection(id);
    else st.setSelection([id]);
  }
}

@Component({
  selector: 'sld-left-panel',
  imports: [SldIconDirective, SldReportBarWidth, SldOutlinePanel],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { style: 'display: contents' },
  template: `
    @if (dense()) {
      @if (open()) {
        <div
          class="absolute z-10"
          style="left: calc(0.75rem + var(--ole-left-inset, 0px) + var(--ole-safe-left, 0px)); right: calc(0.75rem + var(--ole-right-inset, 0px) + var(--ole-safe-right, 0px)); bottom: calc(4rem + var(--ole-bottom-inset, 0px) + var(--ole-safe-bottom, 0px) + 0.75rem)"
        >
          <sld-outline-panel [sheet]="true" (closed)="setOpen(false)" />
        </div>
      }
    } @else {
      <!-- BottomLeft: the outline tab (or open outline panel) at the left end
           of the bottom row; reports its width to the row from mount. -->
      <div
        sldReportBarWidth="left"
        class="absolute z-10 flex flex-col items-start"
        style="bottom: calc(0.75rem + var(--ole-bottom-inset, 0px) + var(--ole-safe-bottom, 0px)); left: calc(0.75rem + var(--ole-left-inset, 0px) + var(--ole-safe-left, 0px)); max-height: calc(100% - 1.5rem)"
      >
        @if (open()) {
          <sld-outline-panel (closed)="setOpen(false)" />
        } @else {
          <button
            type="button"
            [attr.aria-label]="i18n.t('outline.title')"
            [attr.title]="i18n.t('outline.title')"
            [class]="tabCls()"
            (click)="setOpen(true)"
          >
            <svg [sldIcon]="ListTree" class="size-4 shrink-0"></svg>
            @if (!compact()) {
              <span class="text-xs font-medium">{{ i18n.t('outline.title') }}</span>
            }
          </button>
        }
      </div>
    }
  `,
})
export class SldLeftPanel {
  protected readonly i18n = inject(SldI18n);
  private readonly ctx = inject(SldEditorContext);
  protected readonly ListTree = ListTree;

  protected readonly open = fromStore(usePanels, (s) => s.outlineOpen);
  protected readonly dense = computed(() => barAtLeast(this.ctx.barMode(), 'dense'));
  protected readonly compact = computed(() => barAtLeast(this.ctx.barMode(), 'compact'));
  protected readonly tabCls = computed(() =>
    cn(
      'ole-glass flex h-12 items-center rounded-2xl border border-border text-muted-foreground shadow-sm transition-colors hover:bg-accent hover:text-accent-foreground',
      this.compact() ? 'w-12 justify-center' : 'gap-2 px-3',
    ),
  );

  protected setOpen(open: boolean): void {
    usePanels.getState().setOutlineOpen(open);
  }
}
