/**
 * Port of the original's `components/ui/upward-popover.tsx`: an anchored
 * popover that opens upward — used by the bottom-anchored floating toolbar /
 * view toolbar where a downward menu would clip below the viewport. Closes on
 * outside press and Esc; a panel the user works alongside (the checks list)
 * opts out of the outside press with `persistent`.
 *
 * While open, the content carries `ole-upward-popover`, so a host can move its
 * own floating chrome out of the way (`body:has(.ole-upward-popover)`).
 *
 *   <sld-upward-popover [open]="open()" (openChange)="open.set($event)">
 *     <button trigger …>…</button>
 *     …menu items…
 *   </sld-upward-popover>
 *
 * `panelClass` replaces the original's `className` (appended; when it changes
 * a base class, pass `omit` with the base classes it replaced).
 */

import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  computed,
  effect,
  inject,
  input,
  output,
} from '@angular/core';
import { cn } from './cn';

const BASE =
  'ole-glass ole-upward-popover absolute bottom-full right-0 mb-1.5 min-w-52 rounded-md border border-border p-1 shadow-md';

@Component({
  selector: 'sld-upward-popover',
  changeDetection: ChangeDetectionStrategy.OnPush,
  // The original's wrapper is a `<div className="relative">`: block, like a div.
  host: { class: 'relative block' },
  template: `
    <ng-content select="[trigger]" />
    @if (open()) {
      <div role="menu" [class]="cls()" [attr.style]="panelStyle()">
        <ng-content />
      </div>
    }
  `,
})
export class SldUpwardPopover {
  readonly open = input<boolean>(false);
  readonly persistent = input<boolean>(false);
  readonly panelClass = input<string>('');
  readonly omit = input<readonly string[]>([]);
  readonly panelStyle = input<string | null>(null);
  readonly openChange = output<boolean>();

  private readonly host = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;

  protected readonly cls = computed(() => {
    const omit = this.omit();
    const base = omit.length ? BASE.split(' ').filter((c) => !omit.includes(c)).join(' ') : BASE;
    return cn(base, this.panelClass());
  });

  constructor() {
    effect((onCleanup) => {
      if (!this.open()) return;
      const persistent = this.persistent();
      const onClick = (e: MouseEvent) => {
        if (persistent) return;
        if (!this.host.contains(e.target as Node)) this.openChange.emit(false);
      };
      const onKey = (e: KeyboardEvent) => {
        if (e.key === 'Escape') this.openChange.emit(false);
      };
      window.addEventListener('mousedown', onClick);
      window.addEventListener('keydown', onKey);
      onCleanup(() => {
        window.removeEventListener('mousedown', onClick);
        window.removeEventListener('keydown', onKey);
      });
    });
  }
}
