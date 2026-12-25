/**
 * Lucide icons for the chrome.
 *
 * The React original renders `lucide-react` components (`<Undo2
 * className="size-4" />`), which produce
 * `<svg class="lucide lucide-undo-2 size-4" width="24" height="24"
 * stroke-width="2" …>`. The port uses the framework-free `lucide` package and
 * reproduces that exact element, so the original's class strings (and the
 * selectors that reach into buttons, `[&_svg]:size-4`, `[&>svg]:size-4`) work
 * unchanged:
 *
 *   <svg [sldIcon]="Undo2" class="size-4"></svg>
 *
 * Components import the icons they need (`import { Undo2 } from 'lucide'`),
 * so unused icons are tree-shaken.
 *
 * `<sld-icon>` (a wrapper element with a pixel size) is kept for hosts that
 * used it from the public API.
 */

import {
  ChangeDetectionStrategy,
  Component,
  Directive,
  ElementRef,
  effect,
  inject,
  input,
} from '@angular/core';

/** Lucide's icon node shape: `[tag, attrs, children?]`. */
export type IconNode = readonly [string, Record<string, string | number>, ReadonlyArray<IconNode>?];
/** What a component passes in: a whole Lucide icon (`['svg', attrs, children]`). */
export type SldIcon = IconNode | readonly unknown[];

const SVG_NS = 'http://www.w3.org/2000/svg';

/** lucide-react's default attributes. */
const DEFAULT_ATTRS: Record<string, string | number> = {
  xmlns: SVG_NS,
  width: 24,
  height: 24,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  'stroke-width': 2,
  'stroke-linecap': 'round',
  'stroke-linejoin': 'round',
};

function build(node: IconNode): Element {
  const [tag, attrs, children] = node;
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  if (children) for (const c of children) el.appendChild(build(c));
  return el;
}

function childrenOf(icon: SldIcon): ReadonlyArray<IconNode> {
  const node = icon as IconNode;
  if (node[0] === 'svg') return node[2] ?? [];
  // A bare child list (older lucide builds).
  return icon as unknown as ReadonlyArray<IconNode>;
}

/**
 * `<svg [sldIcon]="Icon" class="size-4">` — fills an `<svg>` element with a
 * Lucide icon and lucide-react's default attributes. Class names come from
 * the template, exactly as `className` did in the original.
 */
@Directive({
  selector: 'svg[sldIcon]',
  host: { class: 'lucide', 'aria-hidden': 'true' },
})
export class SldIconDirective {
  readonly icon = input.required<SldIcon | null | undefined>({ alias: 'sldIcon' });
  /** lucide-react's `strokeWidth` prop. */
  readonly strokeWidth = input<number | null>(null);

  constructor() {
    const svg = inject(ElementRef<SVGSVGElement>).nativeElement as SVGSVGElement;
    for (const [k, v] of Object.entries(DEFAULT_ATTRS)) {
      if (!svg.hasAttribute(k)) svg.setAttribute(k, String(v));
    }
    effect(() => {
      const icon = this.icon();
      const sw = this.strokeWidth();
      if (sw != null) svg.setAttribute('stroke-width', String(sw));
      svg.replaceChildren();
      if (!icon) return;
      for (const c of childrenOf(icon)) svg.appendChild(build(c));
    });
  }
}

/** `<sld-icon [icon]="Undo2" [size]="16" />` — a sized wrapper (public API). */
@Component({
  selector: 'sld-icon',
  template: '',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'sld-icon',
    'aria-hidden': 'true',
    '[style.display]': '"inline-flex"',
    '[style.width.px]': 'size()',
    '[style.height.px]': 'size()',
  },
})
export class SldIconComponent {
  readonly icon = input.required<SldIcon>();
  readonly size = input<number>(16);
  readonly strokeWidth = input<number>(2);

  constructor() {
    const host = inject(ElementRef<HTMLElement>).nativeElement as HTMLElement;
    effect(() => {
      const icon = this.icon();
      host.replaceChildren();
      if (!icon) return;
      const svg = document.createElementNS(SVG_NS, 'svg');
      for (const [k, v] of Object.entries(DEFAULT_ATTRS)) svg.setAttribute(k, String(v));
      svg.setAttribute('class', 'lucide');
      svg.setAttribute('width', String(this.size()));
      svg.setAttribute('height', String(this.size()));
      svg.setAttribute('stroke-width', String(this.strokeWidth()));
      for (const c of childrenOf(icon)) svg.appendChild(build(c));
      host.appendChild(svg);
    });
  }
}
