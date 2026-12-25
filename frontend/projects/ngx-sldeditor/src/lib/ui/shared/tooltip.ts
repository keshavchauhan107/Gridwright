/**
 * Port of the original's `components/ui/tooltip.tsx`: a lightweight tooltip
 * shown after a short hover delay, portalled to `<body>` (inside an
 * `.ole-root.ole-portal` wrapper so the scoped utilities and tokens reach it)
 * and flipped below the trigger when there is no room above.
 *
 *   <button [sldTooltip]="'Hide grid (G)'">…</button>
 *   <button [sldTooltip]="tip">…</button>
 *   <ng-template #tip><div class="space-y-0.5">…</div></ng-template>
 *
 * `sldTooltipDisabled` force-disables it (a disabled trigger, an open menu).
 */

import {
  DestroyRef,
  Directive,
  ElementRef,
  TemplateRef,
  ViewContainerRef,
  effect,
  inject,
  input,
  untracked,
  type EmbeddedViewRef,
} from '@angular/core';

const SHOW_DELAY_MS = 350;

const TIP_CLASS =
  'ole-glass pointer-events-none fixed z-[100] max-w-[280px] rounded-md border border-border px-2 py-1 text-[11px] leading-snug text-foreground shadow-md';

let nextId = 0;

@Directive({
  selector: '[sldTooltip]',
  host: {
    '(pointerenter)': 'scheduleShow()',
    '(pointerleave)': 'cancelShow()',
    '(focus)': 'scheduleShow()',
    '(blur)': 'cancelShow()',
  },
})
export class SldTooltip {
  readonly content = input<string | TemplateRef<unknown> | null | undefined>(null, {
    alias: 'sldTooltip',
  });
  readonly disabled = input<boolean | null | undefined>(false, { alias: 'sldTooltipDisabled' });
  /** Template context, when `sldTooltip` is a template. */
  readonly context = input<unknown>(undefined, { alias: 'sldTooltipContext' });
  readonly delayMs = input<number>(SHOW_DELAY_MS, { alias: 'sldTooltipDelay' });

  private readonly host = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;
  private readonly vcr = inject(ViewContainerRef);
  private readonly id = `ole-tip-${++nextId}`;
  private timer: number | undefined;
  private wrapper: HTMLDivElement | null = null;
  private view: EmbeddedViewRef<unknown> | null = null;
  private teardown: (() => void) | null = null;

  constructor() {
    inject(DestroyRef).onDestroy(() => {
      window.clearTimeout(this.timer);
      this.hide();
    });
    // Disabled while open (e.g. the button's own menu opened) → hide.
    effect(() => {
      if (this.disabled()) untracked(() => this.cancelShow());
    });
    // Content changed while open → re-render.
    effect(() => {
      this.content();
      this.context();
      untracked(() => {
        if (!this.wrapper) return;
        this.hide();
        this.show();
      });
    });
  }

  protected scheduleShow(): void {
    if (this.disabled() || !this.content()) return;
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => this.show(), this.delayMs());
  }

  protected cancelShow(): void {
    window.clearTimeout(this.timer);
    this.hide();
  }

  private show(): void {
    if (this.wrapper || typeof document === 'undefined') return;
    const content = this.content();
    if (!content || this.disabled() || !this.host.isConnected) return;
    const wrapper = document.createElement('div');
    wrapper.className = 'ole-root ole-portal';
    const tip = document.createElement('div');
    tip.id = this.id;
    tip.setAttribute('role', 'tooltip');
    tip.className = TIP_CLASS;
    tip.style.top = '-9999px';
    tip.style.left = '-9999px';
    tip.style.opacity = '0';
    tip.style.transition = 'opacity 80ms ease-out';
    if (typeof content === 'string') {
      tip.textContent = content;
    } else {
      this.view = this.vcr.createEmbeddedView(content, this.context() as never);
      this.view.detectChanges();
      for (const n of this.view.rootNodes) tip.appendChild(n as Node);
    }
    wrapper.appendChild(tip);
    document.body.appendChild(wrapper);
    this.wrapper = wrapper;
    this.host.setAttribute('aria-describedby', this.id);

    // Anchor: above the trigger, flipped below when it would clip.
    const t = this.host.getBoundingClientRect();
    const r = tip.getBoundingClientRect();
    const margin = 8;
    let side: 'top' | 'bottom' = 'top';
    let top = t.top - r.height - margin;
    if (top < 4) {
      side = 'bottom';
      top = t.bottom + margin;
    }
    let left = t.left + t.width / 2 - r.width / 2;
    left = Math.max(4, Math.min(left, window.innerWidth - r.width - 4));
    tip.dataset['side'] = side;
    tip.style.top = `${top}px`;
    tip.style.left = `${left}px`;
    tip.style.opacity = '1';

    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') this.hide();
    };
    const onScroll = () => this.hide();
    window.addEventListener('keydown', onKey);
    window.addEventListener('scroll', onScroll, true);
    window.addEventListener('resize', onScroll);
    this.teardown = () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('resize', onScroll);
    };
  }

  private hide(): void {
    this.teardown?.();
    this.teardown = null;
    if (this.view) {
      this.view.destroy();
      this.view = null;
    }
    if (this.wrapper) {
      this.wrapper.remove();
      this.wrapper = null;
      if (this.host.getAttribute('aria-describedby') === this.id) {
        this.host.removeAttribute('aria-describedby');
      }
    }
  }
}
