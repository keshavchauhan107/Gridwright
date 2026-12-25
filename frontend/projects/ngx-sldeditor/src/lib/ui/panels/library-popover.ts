/**
 * Element library popover. Port of the React original's
 * `components/LibraryPopover.tsx`. Visible whenever the place tool is active —
 * the floating toolbar's Place button toggles that tool, and picking an entry
 * here arms `placeKind`. Closing (X) returns to the select tool so the place
 * state and the popover stay in lockstep.
 *
 * Host configuration on top of the original (all optional):
 *   - `config.libraryCategories` — show only these categories, in this order;
 *   - `config.hiddenKinds` — kinds left out of the palette;
 *   - `config.paletteNote` — a short muted note above the search box;
 *   - `--ole-top-inset` / `--ole-left-inset` — the docked (non-sheet) popover
 *     also clears the host's own chrome (the original only honoured them in
 *     the phone-sheet layout; with no insets set the position is identical).
 */

import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  afterRenderEffect,
  computed,
  effect,
  inject,
  input,
  signal,
} from '@angular/core';
import { ChevronDown, Plus, Search, X } from 'lucide';
import { isCustomKind } from '../../core/compiler';
import { atLeast } from '../../core/hooks/editor-tier';
import { useHostActions } from '../../core/hooks/use-host-actions';
import { usePanels } from '../../core/hooks/use-panels';
import type { LocaleKey } from '../../core/i18n';
import { termKey } from '../../core/i18n/circuit-terms';
import { searchEntries } from '../../core/lib/library-search';
import type { LibraryEntry } from '../../core/model';
import { SldEditorContext } from '../editor/editor-context';
import { SldI18n } from '../i18n/i18n.service';
import { cn } from '../shared/cn';
import { SldIconDirective } from '../shared/icon.component';
import { SvgContentDirective } from '../shared/svg-content.directive';
import { fromStore, injectEditorStore, select } from '../store/store-signal';
import {
  CUSTOM_CATEGORY,
  categoryIds,
  groupByCategory,
  readPaletteCollapsed,
  writePaletteCollapsed,
} from './library-groups';

interface RowVm {
  entry: LibraryEntry;
  name: string;
  custom: boolean;
  title: string;
}

interface GroupVm {
  id: string;
  label: string;
  count: string;
  open: boolean;
  rows: RowVm[];
}

// Insets so the popover never reaches the floating chrome:
//  - top: leave room for the TopBar     (12px gutter + 48px toolbar + 8px margin)
//  - bottom: leave room for the bottom-toolbars / outline button
//  - when outline is expanded, leave room for the outline panel (max ~50vh)
const TOP_INSET = 68;

const ROW_BASE =
  'group flex cursor-grab items-center gap-2.5 rounded-md px-2 py-1.5 transition-colors hover:bg-accent active:cursor-grabbing';
const ROW_ARMED = 'bg-accent ring-1 ring-[var(--selection)]/60';
const ROW_RECENT = 'ring-1 ring-[var(--selection)]/30';

@Component({
  selector: 'sld-library-popover',
  imports: [SldIconDirective, SvgContentDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (docked() || visible()) {
      <div
        [class]="docked() ? 'flex h-full w-full flex-col' : sheet() ? 'absolute z-20' : 'absolute left-3 z-20'"
        [attr.style]="docked() ? null : wrapperStyle()"
        role="dialog"
        [attr.aria-label]="i18n.t('library.title')"
      >
        <aside
          [class]="
            docked()
              ? 'flex h-full w-full flex-col overflow-hidden'
              : sheet()
                ? 'ole-glass flex h-full w-full flex-col overflow-hidden rounded-2xl border border-border shadow-md'
                : 'ole-glass flex w-72 flex-col overflow-hidden rounded-2xl border border-border shadow-md'
          "
          [style.max-height]="docked() ? null : maxHeight()"
        >
          <div class="flex items-center gap-1.5 border-b border-border/40 px-3 py-2">
            <span class="flex-1 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
              {{ i18n.t('library.title') }}
            </span>
            <button
              type="button"
              (click)="close()"
              class="rounded-md p-1 text-muted-foreground hover:bg-accent hover:text-accent-foreground"
              [attr.aria-label]="i18n.t('common.close')"
              [attr.title]="i18n.t('common.close')"
            >
              <svg [sldIcon]="X" class="size-3.5"></svg>
            </button>
          </div>

          <!-- LibraryBody -->
          <div class="space-y-1.5 px-2 pb-1.5 pt-2">
            @if (ctx.config().paletteNote; as note) {
              <p class="px-1 text-[11px] leading-snug text-muted-foreground">{{ note }}</p>
            }
            <!-- SearchBox -->
            <div class="relative">
              <svg
                [sldIcon]="Search"
                class="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground"
              ></svg>
              <input
                type="text"
                [value]="query()"
                (input)="query.set($any($event.target).value)"
                [placeholder]="i18n.t('library.searchPlaceholder')"
                class="h-7 w-full rounded-md border border-border/60 bg-background/50 pl-7 pr-7 text-xs placeholder:text-muted-foreground focus:border-border focus:outline-none focus:ring-1 focus:ring-ring"
                [attr.aria-label]="i18n.t('library.searchAria')"
              />
              @if (query()) {
                <button
                  type="button"
                  [attr.aria-label]="i18n.t('library.clearSearch')"
                  (click)="query.set('')"
                  class="absolute right-1 top-1/2 -translate-y-1/2 rounded-sm p-0.5 text-muted-foreground hover:bg-accent hover:text-accent-foreground"
                >
                  <svg [sldIcon]="X" class="size-3"></svg>
                </button>
              }
            </div>
            @if (onCreateComponent(); as create) {
              <!-- Offered here rather than in a menu because the moment you need it
                   is the moment you have searched the palette and come up empty. -->
              <button
                type="button"
                (click)="create()"
                class="flex w-full cursor-pointer items-center gap-1.5 rounded-md border border-dashed border-border px-2 py-1.5 text-[11px] font-medium text-muted-foreground transition-colors hover:border-solid hover:bg-accent hover:text-accent-foreground"
              >
                <svg [sldIcon]="Plus" class="size-3.5 shrink-0"></svg>
                <span class="truncate">{{ i18n.t('library.createComponent') }}</span>
              </button>
            }
          </div>
          <div class="flex-1 overflow-y-auto px-2 pb-2">
            @if (noMatch()) {
              <p class="px-3 py-6 text-center text-xs text-muted-foreground">
                {{ i18n.t('library.empty') }}
              </p>
            } @else {
              @for (g of groups(); track g.id) {
                <details class="group mb-2 last:mb-0" [open]="g.open" (toggle)="onToggle(g.id, $event)">
                  <summary
                    class="flex cursor-pointer select-none items-center gap-1.5 rounded-md px-2 py-1.5 text-[11px] font-semibold uppercase tracking-wide text-muted-foreground hover:bg-accent hover:text-accent-foreground"
                  >
                    <svg
                      [sldIcon]="ChevronDown"
                      class="size-3 transition-transform [details:not([open])>summary>&]:-rotate-90"
                    ></svg>
                    <span class="flex-1">{{ g.label }}</span>
                    <!-- CountChip -->
                    <span
                      class="rounded bg-muted/50 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-muted-foreground/80"
                    >{{ g.count }}</span>
                  </summary>
                  <ul class="mt-0.5 space-y-px">
                    @for (r of g.rows; track r.entry.id) {
                      <!-- ElementRow -->
                      <li
                        [class]="rowClass(r.entry.id)"
                        draggable="true"
                        (dragstart)="onDragStart($event, r.entry)"
                        (click)="pick(r.entry.id)"
                        [attr.data-kind]="r.entry.id"
                        [attr.title]="r.title"
                      >
                        <div class="flex h-7 w-12 shrink-0 items-center justify-center">
                          <svg
                            [attr.viewBox]="r.entry.viewBox"
                            class="ole-symbol size-full"
                            preserveAspectRatio="xMidYMid meet"
                            [sldSvgContent]="r.entry.svg"
                          ></svg>
                        </div>
                        <span class="truncate text-xs text-foreground/80 group-hover:text-accent-foreground">
                          {{ r.name }}
                        </span>
                        @if (r.custom) {
                          <!-- The group heading already says these are the document's
                               own, but a search cuts across groups and this is exactly
                               when it matters: a custom symbol is local vocabulary
                               that nobody else's palette has. -->
                          <span
                            class="ml-auto shrink-0 rounded-sm border border-border/70 px-1 py-px font-mono text-[9px] leading-none text-muted-foreground/70"
                            [attr.title]="i18n.t('library.customHint')"
                          >
                            {{ i18n.t('library.customTag') }}
                          </span>
                        }
                      </li>
                    }
                  </ul>
                </details>
              }
            }
          </div>
        </aside>
      </div>
    }
  `,
})
export class SldLibraryPopover {
  /** Render inside a host's side panel, always shown, instead of the popover the Place tool opens (ngx-sldeditor addition). */
  readonly docked = input(false);
  protected readonly i18n = inject(SldI18n);
  protected readonly ctx = inject(SldEditorContext);
  private readonly store = injectEditorStore();
  private readonly host = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;

  protected readonly Search = Search;
  protected readonly X = X;
  protected readonly Plus = Plus;
  protected readonly ChevronDown = ChevronDown;

  private readonly open = select((s) => s.activeTool === 'place');
  private readonly placeKind = select((s) => s.placeKind);
  private readonly outlineOpen = fromStore(usePanels, (s) => s.outlineOpen);
  protected readonly sheet = computed(() => atLeast(this.ctx.tier(), 'dense'));

  /**
   * Phone-class flow: the library is a full-canvas picker that pops up while
   * place mode is active *and* no element is armed yet. Picking an entry arms
   * `placeKind` and hides the picker so the canvas is clear for the placement
   * gesture; PlaceTool clears `placeKind` after each drop on touch
   * (`disarmPlaceOnPhone`), so the picker reappears for the next pick.
   */
  protected readonly visible = computed(
    () => this.open() && !(this.sheet() && this.placeKind() != null),
  );

  /** The editor's height — the original measured against `100vh` (its demo fills the window). */
  private readonly editorHeight = signal<number | null>(null);

  protected readonly wrapperStyle = computed(() =>
    this.sheet()
      ? // Phone-class layout: fill the canvas area between the top bar and the
        // unified bottom bar.
        `top: calc(${TOP_INSET}px + var(--ole-top-inset, 0px) + var(--ole-safe-top, 0px)); ` +
        'left: calc(0.75rem + var(--ole-left-inset, 0px) + var(--ole-safe-left, 0px)); ' +
        'right: calc(0.75rem + var(--ole-right-inset, 0px) + var(--ole-safe-right, 0px)); ' +
        'bottom: calc(4rem + var(--ole-bottom-inset, 0px) + var(--ole-safe-bottom, 0px) + 0.75rem)'
      : // Wider viewports keep the classic 288px left-anchored dock.
        `top: calc(${TOP_INSET}px + var(--ole-top-inset, 0px) + var(--ole-safe-top, 0px)); ` +
        'left: calc(0.75rem + var(--ole-left-inset, 0px) + var(--ole-safe-left, 0px))',
  );

  protected readonly maxHeight = computed(() => {
    if (this.sheet()) return null;
    // Outline panel max-height (when library open) is `min(40vh, ...)`,
    // anchored at bottom-3, so reserved bottom space = 40vh + 12px (anchor) +
    // 8px (gap).
    const bottom = this.outlineOpen() ? 'calc(40vh + 20px)' : '68px';
    const h = this.editorHeight();
    const full = h == null ? '100vh' : `${h}px`;
    return (
      `calc(${full} - ${TOP_INSET}px - ${bottom} - var(--ole-top-inset, 0px) - ` +
      'var(--ole-safe-top, 0px) - var(--ole-bottom-inset, 0px) - var(--ole-safe-bottom, 0px))'
    );
  });

  // ------------------------------------------------------------- body
  protected readonly query = signal('');
  private readonly collapsed = signal<Set<string>>(readPaletteCollapsed());

  private readonly library = select((s) => s.internal.library);
  private readonly diagramType = select((s) => s.internal.diagramType);
  private readonly armedKind = select((s) => (s.activeTool === 'place' ? s.placeKind : null));
  /**
   * On phone the library re-opens between every drop, so highlight the most
   * recently placed kind and scroll it into view — keeps "drop another of the
   * same" cheap without forcing the user to re-find it in the list.
   */
  private readonly lastPlaceKind = select((s) =>
    s.activeTool === 'place' && s.placeKind == null ? s.lastPlaceKind : null,
  );
  private readonly recentKind = computed(() => (this.sheet() ? this.lastPlaceKind() : null));
  protected readonly onCreateComponent = fromStore(useHostActions, (s) => s.onCreateComponent);

  private readonly isSearching = computed(() => this.query().trim().length > 0);

  // Browsing and search both list the document type's symbols.
  private readonly paletteByCat = computed(() =>
    groupByCategory(this.library(), this.diagramType(), new Set(this.ctx.config().hiddenKinds)),
  );
  private readonly browseCategories = computed(() =>
    categoryIds(this.paletteByCat(), this.ctx.config().libraryCategories),
  );

  // Search keeps the category groups, but best matches first: within a group
  // by score (name hit > keyword > description), and the groups by their best
  // hit, so "lamp" opens on the indicator light rather than whatever group
  // happens to come first in the palette.
  private readonly search = computed(() => {
    if (!this.isSearching()) return null;
    const query = this.query();
    const locale = this.i18n.locale();
    const byCat: Record<string, LibraryEntry[]> = {};
    const best: Record<string, number> = {};
    for (const [cat, entries] of Object.entries(this.paletteByCat())) {
      const hits = searchEntries(entries, query, locale);
      if (!hits.length) continue;
      byCat[cat] = hits.map((h) => h.entry);
      best[cat] = hits[0].score;
    }
    const order = this.browseCategories()
      .filter((c) => byCat[c])
      .sort((a, b) => best[b] - best[a]);
    return { byCat, order };
  });

  protected readonly noMatch = computed(() => {
    const s = this.search();
    return this.isSearching() && !!s && Object.values(s.byCat).every((e) => !e?.length);
  });

  protected readonly groups = computed<GroupVm[]>(() => {
    const s = this.search();
    const paletteByCat = this.paletteByCat();
    const filteredByCat = s ? s.byCat : paletteByCat;
    const categories = s ? s.order : this.browseCategories();
    const searching = this.isSearching();
    const collapsed = this.collapsed();
    const circuit = this.diagramType() === 'circuit';
    const out: GroupVm[] = [];
    for (const catId of categories) {
      const entries = filteredByCat[catId];
      if (!entries?.length) continue;
      const total = paletteByCat[catId]?.length ?? entries.length;
      out.push({
        id: catId,
        label:
          catId === CUSTOM_CATEGORY
            ? this.i18n.t('cat.custom')
            : this.i18n.t(termKey(`cat.${catId}` as LocaleKey, circuit)),
        count: searching && entries.length !== total ? `${entries.length}/${total}` : String(total),
        open: searching || !collapsed.has(catId),
        rows: entries.map((entry) => this.row(entry)),
      });
    }
    return out;
  });

  constructor() {
    // Track the editor's height (the original's `100vh`, see maxHeight).
    effect((onCleanup) => {
      const root = this.ctx.root();
      if (!root || typeof ResizeObserver === 'undefined') return;
      const apply = () => this.editorHeight.set(root.clientHeight || null);
      apply();
      const ro = new ResizeObserver(apply);
      ro.observe(root);
      onCleanup(() => ro.disconnect());
    });
    afterRenderEffect(() => {
      const kind = this.recentKind();
      if (!kind) return;
      const li = this.host.querySelector<HTMLElement>(`li[data-kind="${CSS.escape(kind)}"]`);
      li?.scrollIntoView({ block: 'nearest' });
    });
  }

  private row(entry: LibraryEntry): RowVm {
    const name = this.i18n.lib(`${entry.id}.name`, entry.name);
    const description = this.i18n.lib(`${entry.id}.desc`, entry.description ?? '');
    return {
      entry,
      name,
      custom: isCustomKind(entry.id),
      title: description
        ? `${name} — ${description}`
        : `${name} — ${this.i18n.t('library.itemHint')}`,
    };
  }

  protected rowClass(kind: string): string {
    return cn(
      ROW_BASE,
      this.armedKind() === kind ? ROW_ARMED : this.recentKind() === kind ? ROW_RECENT : '',
    );
  }

  protected close(): void {
    this.store.getState().setActiveTool(this.sheet() ? 'pan' : 'select');
  }

  protected onToggle(catId: string, e: Event): void {
    if (this.isSearching()) return;
    const isOpen = (e.target as HTMLDetailsElement).open;
    const prev = this.collapsed();
    if (isOpen ? !prev.has(catId) : prev.has(catId)) return;
    const next = new Set(prev);
    if (isOpen) next.delete(catId);
    else next.add(catId);
    writePaletteCollapsed(next);
    this.collapsed.set(next);
  }

  protected pick(kind: string): void {
    this.store.getState().setActiveTool('place', { placeKind: kind });
  }

  protected onDragStart(e: DragEvent, entry: LibraryEntry): void {
    const dt = e.dataTransfer;
    if (!dt) return;
    dt.effectAllowed = 'copy';
    dt.setData('application/x-oneline-kind', entry.id);
    dt.setData('text/plain', entry.id);
    const ghost = document.createElement('div');
    ghost.className = 'ole-glass';
    ghost.style.cssText = [
      'position:absolute',
      'top:-9999px',
      'left:-9999px',
      'width:64px',
      'height:64px',
      'display:flex',
      'align-items:center',
      'justify-content:center',
      'border-radius:12px',
      'border:1px solid var(--border)',
      'box-shadow:0 4px 12px rgba(0,0,0,0.12)',
      'color:var(--foreground)',
      'padding:8px',
    ].join(';');
    ghost.innerHTML = `<svg class="ole-symbol" viewBox="${entry.viewBox}" width="48" height="48" preserveAspectRatio="xMidYMid meet">${entry.svg}</svg>`;
    // The original appended to <body>, which is its `.ole-root`; here the
    // ghost goes into the editor root so it picks up the tokens.
    (this.ctx.root() ?? document.body).appendChild(ghost);
    dt.setDragImage(ghost, 32, 32);
    setTimeout(() => ghost.remove(), 0);
  }
}
