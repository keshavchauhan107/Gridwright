import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  afterNextRender,
  computed,
  inject,
  input,
} from '@angular/core';

/** Time for each trail to complete one revolution of its ring. */
const REVOLUTION_MS = 1400;
const MIN_OPACITY = 0.14;
/** Trail length as a fraction of the ring. */
const TRAIL_LENGTH = 0.28;

type Ring = [number, number][];

function clockwiseRing(size: number, inset: number): Ring {
  const start = inset;
  const end = size - inset - 1;
  const ring: Ring = [];
  for (let col = start; col <= end; col++) ring.push([start, col]);
  for (let row = start + 1; row <= end; row++) ring.push([row, end]);
  for (let col = end - 1; col >= start; col--) ring.push([end, col]);
  for (let row = end - 1; row > start; row--) ring.push([row, start]);
  return ring;
}

/**
 * Angular port of OpenUI's DotMatrixLoader: a 5×5 (or compact 4×4) dot grid where two comet trails orbit
 * in lockstep, one clockwise around the perimeter and one counter-clockwise around the inner ring.
 */
@Component({
  selector: 'app-dot-matrix-loader',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    role: 'status',
    'aria-live': 'polite',
    '[attr.aria-label]': 'label()',
    '[style.--grid]': 'grid()',
    '[style.--size.px]': 'size() ?? (variant() === "compact" ? 24 : 36)',
  },
  template: `@for (cell of cells(); track $index) { <span></span> }`,
  styles: `
    :host { display: grid; grid-template-columns: repeat(var(--grid), 1fr); width: var(--size); height: var(--size); flex: none; }
    span { justify-self: center; align-self: center; width: 68%; aspect-ratio: 1; border-radius: 50%;
      background: var(--loader-dot, var(--brand)); opacity: .14; }
  `,
})
export class DotMatrixLoaderComponent {
  readonly variant = input<'default' | 'compact'>('default');
  readonly size = input<number | null>(null);
  readonly label = input('Loading');

  protected readonly grid = computed(() => (this.variant() === 'compact' ? 4 : 5));
  protected readonly cells = computed(() => Array.from({ length: this.grid() ** 2 }));

  constructor() {
    const host = inject<ElementRef<HTMLElement>>(ElementRef).nativeElement;
    let frame = 0;
    afterNextRender(() => {
      if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      const size = this.grid();
      const dots = Array.from(host.children) as HTMLElement[];
      const outer = clockwiseRing(size, 0);
      const inner = clockwiseRing(size, 1);
      const paint = (ring: Ring, head: number) => {
        const tail = ring.length * TRAIL_LENGTH;
        ring.forEach(([row, col], i) => {
          const behind = (head - i + ring.length) % ring.length;
          const ahead = (i - head + ring.length) % ring.length;
          const lead = ahead < 1 ? 1 - ahead : 0; // fade the next dot in before the head reaches it
          const intensity = Math.max(Math.exp(-behind / tail), lead * lead * (3 - 2 * lead));
          dots[row * size + col].style.opacity = String(MIN_OPACITY + (1 - MIN_OPACITY) * intensity);
        });
      };
      const tick = (now: number) => {
        const progress = (now % REVOLUTION_MS) / REVOLUTION_MS;
        paint(outer, progress * outer.length);
        paint(inner, (1 - progress) * inner.length);
        frame = requestAnimationFrame(tick);
      };
      frame = requestAnimationFrame(tick);
    });
    inject(DestroyRef).onDestroy(() => cancelAnimationFrame(frame));
  }
}
