import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  OnDestroy,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  viewChild,
  afterRenderEffect,
} from '@angular/core';

import { EquipmentCatalogue, ratings } from '../../core/equipment-catalogue';
import { Equipment } from '../../core/models';

interface Group {
  label: string;
  items: Equipment[];
}

/**
 * Searchable equipment chooser (combobox) used by the network tools and the properties panel.
 * Items are grouped by rated voltage, filterable by kV and phases, and keyboard navigable.
 * The list floats over the page (position: fixed) so scrolling side panels never clip it.
 */
@Component({
  selector: 'app-equipment-picker',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <button
      #trigger
      type="button"
      class="trigger"
      role="combobox"
      aria-haspopup="listbox"
      [attr.aria-expanded]="open()"
      [class.open]="open()"
      [disabled]="disabled()"
      (click)="toggle()"
      (keydown.arrowdown)="openList($event)"
    >
      @if (selected(); as e) {
        <span class="value">
          <span class="id">{{ e.id }}</span>
          <span class="chips">
            @for (r of rate(e); track r) { <span class="chip">{{ r }}</span> }
            @if (catalogue.typical().has(e.id)) { <span class="chip typical">Typical</span> }
          </span>
        </span>
      } @else if (value()) {
        <span class="value"><span class="id">{{ value() }}</span><span class="chips"><span class="chip warn">not in library</span></span></span>
      } @else {
        <span class="value placeholder">{{ items().length ? placeholder() : 'Loading library...' }}</span>
      }
      <svg class="chev" viewBox="0 0 24 24"><path d="M6 9l6 6 6-6" /></svg>
    </button>

    @if (open()) {
      <div #pop class="pop" [class.up]="pos().up" [style.left.px]="pos().left" [style.top.px]="pos().top" [style.width.px]="pos().width"
        [style.max-height.px]="pos().maxHeight" (keydown)="onKey($event)">
        <div class="search">
          <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></svg>
          <input #search type="text" placeholder="Search by name, rating or kV" [value]="query()"
            (input)="query.set($any($event.target).value); active.set(0)" aria-label="Search equipment" />
          @if (query()) { <button type="button" class="clear" aria-label="Clear search" (click)="query.set(''); search.focus()">&times;</button> }
        </div>
        @if (kvOptions().length > 1 || phaseOptions().length > 1) {
          <div class="filters" role="group" aria-label="Filters">
            <button type="button" [class.on]="kv() === null && phase() === null" (click)="kv.set(null); phase.set(null); active.set(0)">All</button>
            @for (k of kvOptions(); track k) {
              <button type="button" [class.on]="kv() === k" (click)="kv.set(kv() === k ? null : k); active.set(0)">{{ k }} kV</button>
            }
            @if (phaseOptions().length > 1) {
              <span class="divider"></span>
              @for (p of phaseOptions(); track p) {
                <button type="button" [class.on]="phase() === p" (click)="phase.set(phase() === p ? null : p); active.set(0)">{{ p }}P</button>
              }
            }
          </div>
        }
        <div class="list" role="listbox" [attr.aria-label]="placeholder()">
          @for (g of groups(); track g.label) {
            <div class="group">{{ g.label }} <span>{{ g.items.length }}</span></div>
            @for (e of g.items; track e.id) {
              @let i = index().get(e);
              <div
                class="option"
                role="option"
                [attr.id]="'opt-' + i"
                [attr.aria-selected]="e.id === value()"
                [class.active]="active() === i"
                [class.selected]="e.id === value()"
                (mouseenter)="active.set(i!)"
                (click)="choose(e)"
              >
                <span class="tick">@if (e.id === value()) { <svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg> }</span>
                <span class="body">
                  <span class="id">{{ e.id }}</span>
                  @if (e.description && e.description !== e.id) { <span class="desc">{{ e.description }}</span> }
                </span>
                <span class="chips">
                  @if (catalogue.typical().has(e.id)) { <span class="chip typical">Typical</span> }
                  @for (r of rate(e); track r) { <span class="chip">{{ r }}</span> }
                </span>
              </div>
            }
          } @empty {
            <p class="empty">No equipment matches{{ query() ? ' "' + query() + '"' : '' }}.</p>
          }
        </div>
        <footer>{{ flat().length }} of {{ items().length }} items · ↑↓ to move, Enter to choose</footer>
      </div>
    }
  `,
  styleUrl: './equipment-picker.component.css',
  host: { '(document:pointerdown)': 'onOutside($event)', '(window:resize)': 'close()' },
})
export class EquipmentPickerComponent implements OnDestroy {
  protected readonly catalogue = inject(EquipmentCatalogue);
  private readonly host = inject(ElementRef<HTMLElement>);

  /** Library items to choose from. */
  readonly items = input<Equipment[]>([]);
  /** Selected equipment id. */
  readonly value = input<string | null | undefined>(null);
  readonly placeholder = input('Choose equipment');
  readonly disabled = input(false);
  readonly valueChange = output<string>();

  protected readonly open = signal(false);
  protected readonly query = signal('');
  protected readonly kv = signal<number | null>(null);
  protected readonly phase = signal<number | null>(null);
  protected readonly active = signal(0);
  protected readonly pos = signal({ left: 0, top: 0, width: 340, maxHeight: 380, up: false });
  private readonly trigger = viewChild.required<ElementRef<HTMLButtonElement>>('trigger');
  private readonly searchEl = viewChild<ElementRef<HTMLInputElement>>('search');
  private readonly pop = viewChild<ElementRef<HTMLDivElement>>('pop');

  protected readonly selected = computed(() => this.items().find((e) => e.id === this.value()) ?? null);
  protected readonly kvOptions = computed(() => uniq(this.items().map((e) => e.rated_kv)).sort((a, b) => a - b));
  protected readonly phaseOptions = computed(() => uniq(this.items().map((e) => e.phases)).sort((a, b) => a - b));

  protected readonly groups = computed<Group[]>(() => {
    const terms = this.query().toLowerCase().split(/\s+/).filter(Boolean);
    const kv = this.kv();
    const phase = this.phase();
    const matches = this.items().filter((e) => {
      if (kv !== null && e.rated_kv !== kv) return false;
      if (phase !== null && e.phases !== phase) return false;
      const text = `${e.id} ${e.description ?? ''} ${ratings(e).join(' ')}`.toLowerCase();
      return terms.every((t) => text.includes(t));
    });
    const byKv = new Map<number | null, Equipment[]>();
    for (const e of matches.sort(compare)) {
      const key = e.rated_kv ?? null;
      byKv.set(key, [...(byKv.get(key) ?? []), e]);
    }
    return [...byKv.entries()]
      .sort(([a], [b]) => (a ?? Infinity) - (b ?? Infinity))
      .map(([k, items]) => ({ label: k === null ? 'Unrated voltage' : `${k} kV`, items }));
  });
  protected readonly flat = computed(() => this.groups().flatMap((g) => g.items));
  protected readonly index = computed(() => new Map(this.flat().map((e, i) => [e, i])));

  constructor() {
    // Keep the highlighted option visible while moving with the keyboard.
    effect(() => {
      const index = this.active();
      if (!this.open()) return;
      // scroll only the list: scrollIntoView would also scroll the sheet around the picker, and an outside
      // scroll closes the picker (it sometimes closed as it opened)
      queueMicrotask(() => {
        const pop = this.pop()?.nativeElement;
        const option = pop?.querySelector<HTMLElement>(`#opt-${index}`);
        const list = option?.closest<HTMLElement>('.list');
        if (!option || !list) return;
        const o = option.getBoundingClientRect();
        const l = list.getBoundingClientRect();
        if (o.top < l.top) list.scrollTop -= l.top - o.top;
        else if (o.bottom > l.bottom) list.scrollTop += o.bottom - l.bottom;
      });
    });
    // The list is position: fixed. Inside the SLD editor's glass right panel (backdrop-filter, overflow hidden)
    // that panel would become its containing block and clip it, so there it lives on <body> while open.
    afterRenderEffect(() => {
      const el = this.pop()?.nativeElement;
      if (el && el.parentElement !== document.body && (this.host.nativeElement as HTMLElement).closest('.ole-root')) {
        document.body.appendChild(el);
        this.place();
      }
    });
    window.addEventListener('scroll', this.onScroll, true);
  }

  ngOnDestroy(): void {
    this.pop()?.nativeElement.remove();
    window.removeEventListener('scroll', this.onScroll, true);
  }

  protected rate(e: Equipment): string[] {
    return ratings(e);
  }

  protected toggle(): void {
    if (this.open()) this.close();
    else this.show();
  }

  protected openList(event: Event): void {
    event.preventDefault();
    if (!this.open()) this.show();
  }

  private show(): void {
    this.place();
    this.query.set('');
    this.kv.set(null);
    this.phase.set(null);
    this.open.set(true);
    queueMicrotask(() => {
      const index = this.flat().findIndex((e) => e.id === this.value());
      this.active.set(Math.max(0, index));
      this.searchEl()?.nativeElement.focus({ preventScroll: true });
    });
  }

  close(): void {
    this.open.set(false);
  }

  /** Below the trigger, or above it when there is more room there; never wider than the viewport. */
  private place(): void {
    const r = this.trigger().nativeElement.getBoundingClientRect();
    const width = Math.min(Math.max(r.width, 360), window.innerWidth - 16);
    const left = Math.min(Math.max(8, r.right - width), window.innerWidth - width - 8);
    const below = window.innerHeight - r.bottom - 12;
    const above = r.top - 12;
    const up = below < 300 && above > below;
    const maxHeight = Math.min(440, up ? above : below);
    this.pos.set({ left, width, maxHeight, up, top: up ? r.top - 4 - maxHeight : r.bottom + 4 });
  }

  protected choose(e: Equipment): void {
    this.valueChange.emit(e.id);
    this.close();
    this.trigger().nativeElement.focus();
  }

  protected onKey(event: KeyboardEvent): void {
    const count = this.flat().length;
    switch (event.key) {
      case 'ArrowDown':
        this.active.set(count ? (this.active() + 1) % count : 0);
        break;
      case 'ArrowUp':
        this.active.set(count ? (this.active() - 1 + count) % count : 0);
        break;
      case 'Enter': {
        const item = this.flat()[this.active()];
        if (item) this.choose(item);
        break;
      }
      case 'Escape':
        this.close();
        this.trigger().nativeElement.focus();
        break;
      default:
        return;
    }
    event.preventDefault();
    event.stopPropagation(); // Esc here must not also cancel the active map tool
  }

  protected onOutside(event: PointerEvent): void {
    if (this.open() && !this.host.nativeElement.contains(event.target as Node)) this.close();
  }

  private readonly onScroll = (event: Event) => {
    if (this.open() && !this.pop()?.nativeElement.contains(event.target as Node)) this.close();
  };
}

function uniq(values: (number | null | undefined)[]): number[] {
  return [...new Set(values.filter((v): v is number => typeof v === 'number'))];
}

/** Smallest rating first, then by name. */
function compare(a: Equipment, b: Equipment): number {
  const ra = a.rated_kva ?? a.rated_current_a ?? 0;
  const rb = b.rated_kva ?? b.rated_current_a ?? 0;
  return ra - rb || a.id.localeCompare(b.id, undefined, { numeric: true });
}
