/**
 * Right-click / long-press menu. Port of the React `ContextMenuHost`: items
 * are built on demand by the caller and passed to `SldContextMenu.open()`.
 * The host component measures itself after render and flips to stay inside
 * the window; it dismisses on outside press, Esc, wheel and window blur.
 *
 * One `SldContextMenu` is provided per `<sld-editor>`; the
 * `<sld-context-menu-host>` it renders lives inside the editor root so it
 * inherits the editor's design tokens.
 */

import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  Injectable,
  afterRenderEffect,
  effect,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { cn } from './cn';
import { SldIconDirective, type SldIcon } from './icon.component';

export interface ContextMenuItem {
  type?: 'item';
  label: string;
  shortcut?: string;
  icon?: SldIcon;
  onSelect: () => void;
  disabled?: boolean;
  destructive?: boolean;
}
export interface ContextMenuSeparator {
  type: 'separator';
}
export type ContextMenuEntry = ContextMenuItem | ContextMenuSeparator;

interface MenuState {
  open: boolean;
  x: number;
  y: number;
  items: ContextMenuEntry[];
}

@Injectable()
export class SldContextMenu {
  readonly state = signal<MenuState>({ open: false, x: 0, y: 0, items: [] });

  open(x: number, y: number, items: ContextMenuEntry[]): void {
    this.state.set({ open: true, x, y, items });
  }

  close(): void {
    if (this.state().open) this.state.update((s) => ({ ...s, open: false }));
  }
}

const VIEWPORT_PAD = 8;

@Component({
  selector: 'sld-context-menu-host',
  imports: [SldIconDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (menu.state().open) {
      <div
        #panel
        role="menu"
        aria-orientation="vertical"
        class="ole-glass fixed z-50 min-w-[200px] rounded-md border border-border p-1 text-sm shadow-md"
        [style.left.px]="pos()?.left ?? menu.state().x"
        [style.top.px]="pos()?.top ?? menu.state().y"
        [style.visibility]="pos() ? 'visible' : 'hidden'"
        (contextmenu)="$event.preventDefault()"
      >
        @for (entry of menu.state().items; track $index) {
          @if (entry.type === 'separator') {
            <div role="separator" class="my-1 h-px bg-border"></div>
          } @else {
            <button
              type="button"
              role="menuitem"
              [disabled]="entry.disabled"
              [class]="itemClass(entry)"
              (click)="pick(entry)"
            >
              <span class="flex items-center gap-2">
                @if (entry.icon) {
                  <svg [sldIcon]="entry.icon" class="size-4"></svg>
                }
                <span>{{ entry.label }}</span>
              </span>
              @if (entry.shortcut) {
                <span class="text-xs text-muted-foreground">{{ entry.shortcut }}</span>
              }
            </button>
          }
        }
      </div>
    }
  `,
})
export class SldContextMenuHostComponent {
  protected readonly menu = inject(SldContextMenu);
  private readonly panel = viewChild<ElementRef<HTMLDivElement>>('panel');
  protected readonly pos = signal<{ left: number; top: number } | null>(null);

  constructor() {
    // New open → re-measure.
    effect(() => {
      this.menu.state();
      this.pos.set(null);
    });
    afterRenderEffect(() => {
      const st = this.menu.state();
      const el = this.panel()?.nativeElement;
      if (!st.open || !el || this.pos()) return;
      const r = el.getBoundingClientRect();
      let left = st.x;
      let top = st.y;
      if (left + r.width > window.innerWidth - VIEWPORT_PAD) {
        left = Math.max(VIEWPORT_PAD, st.x - r.width);
      }
      if (top + r.height > window.innerHeight - VIEWPORT_PAD) {
        top = Math.max(VIEWPORT_PAD, st.y - r.height);
      }
      this.pos.set({ left, top });
    });
    effect((onCleanup) => {
      if (!this.menu.state().open) return;
      const close = () => this.menu.close();
      const onPointerDown = (e: PointerEvent) => {
        const el = this.panel()?.nativeElement;
        if (el && !el.contains(e.target as Node)) close();
      };
      const onKey = (e: KeyboardEvent) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          close();
        }
      };
      document.addEventListener('pointerdown', onPointerDown, true);
      document.addEventListener('keydown', onKey, true);
      window.addEventListener('wheel', close, { passive: true });
      window.addEventListener('blur', close);
      onCleanup(() => {
        document.removeEventListener('pointerdown', onPointerDown, true);
        document.removeEventListener('keydown', onKey, true);
        window.removeEventListener('wheel', close);
        window.removeEventListener('blur', close);
      });
    });
  }

  protected itemClass(entry: ContextMenuItem): string {
    return cn(
      'flex w-full items-center justify-between gap-3 rounded-sm px-2 py-1.5 text-left',
      // tailwind-merge in the original drops the plain hover colours when the
      // destructive ones apply.
      entry.destructive ? '' : 'hover:bg-accent hover:text-accent-foreground',
      'focus-visible:bg-accent focus-visible:text-accent-foreground focus-visible:outline-none',
      entry.destructive && 'text-destructive hover:bg-destructive/10 hover:text-destructive',
      entry.disabled && 'pointer-events-none text-muted-foreground opacity-60',
    );
  }

  protected pick(entry: ContextMenuItem): void {
    this.menu.close();
    entry.onSelect();
  }
}
