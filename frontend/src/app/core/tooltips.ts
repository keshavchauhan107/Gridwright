import { DOCUMENT } from '@angular/common';
import { Injectable, NgZone, inject } from '@angular/core';

const DELAY_MS = 350;
const GAP = 8;
const MARGIN = 8;

/**
 * App-wide styled tooltips. Every element with a `title` gets the app's tooltip (dark card, arrow, fade-in)
 * instead of the browser's plain one: on hover the title moves to `data-tip` (so the native one never shows) and a
 * single floating element shows it below the element, or above when there is no room, kept inside the window.
 * Text after a line break or " — " is shown as a second, lighter line. A pressed control does not show it again until
 * the pointer has left, so that it does not cover what the press has opened. Started once by the app shell.
 */
@Injectable({ providedIn: 'root' })
export class Tooltips {
  private readonly doc = inject(DOCUMENT);
  private readonly zone = inject(NgZone);
  private tip: HTMLDivElement | null = null;
  private target: HTMLElement | null = null;
  private pressed: HTMLElement | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;

  start(): void {
    this.zone.runOutsideAngular(() => {
      const d = this.doc;
      d.addEventListener('pointerover', (e) => this.over(e), true);
      d.addEventListener('pointerout', (e) => this.out(e), true);
      d.addEventListener('pointerdown', (e) => this.press(e), true);
      for (const type of ['keydown', 'wheel', 'scroll'] as const) d.addEventListener(type, () => this.hide(), true);
      // reached with the keyboard; a click focuses a button as well
      d.addEventListener('focusin', (e) => (e.target as Element).matches(':focus-visible') && this.over(e), true);
      d.addEventListener('focusout', () => this.hide(), true);
    });
  }

  private over(e: Event): void {
    const el = titled(e);
    if (!el || el === this.target) return;
    // the native tooltip would show the title too: keep it as data-tip only
    const title = el.getAttribute('title');
    if (title !== null) {
      if (title.trim()) el.setAttribute('data-tip', title);
      el.removeAttribute('title');
    }
    const text = el.getAttribute('data-tip');
    this.hide();
    if (!text?.trim() || el === this.pressed || el.closest('[data-tip-off]')) return;
    this.target = el;
    this.timer = setTimeout(() => this.show(el, text), DELAY_MS);
  }

  private press(e: Event): void {
    this.pressed = titled(e);
    this.hide();
  }

  private out(e: Event): void {
    const to = (e as PointerEvent).relatedTarget as Node | null;
    if (!to || !this.pressed?.contains(to)) this.pressed = null;
    if (this.target && to && this.target.contains(to)) return;
    this.hide();
  }

  private show(el: HTMLElement, text: string): void {
    if (!el.isConnected) return;
    const tip = this.element();
    const [head, ...rest] = text.split(/\n| — /);
    tip.replaceChildren();
    const main = this.doc.createElement('span');
    main.className = 'app-tip-head';
    main.textContent = head.trim();
    tip.append(main);
    if (rest.length) {
      const sub = this.doc.createElement('span');
      sub.className = 'app-tip-sub';
      sub.textContent = rest.join(' — ').trim();
      tip.append(sub);
    }
    tip.classList.remove('on', 'above');
    tip.style.left = '0px';
    tip.style.top = '0px';
    tip.style.display = 'block';
    const r = el.getBoundingClientRect();
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    const vw = this.doc.documentElement.clientWidth;
    const vh = this.doc.documentElement.clientHeight;
    tip.classList.remove('side');
    // to the left: inside [data-tip-pos=left] (the map's tool column), or small controls at the window's right edge
    const wantsLeft = el.closest("[data-tip-pos=left]") !== null || (r.width < 60 && r.right > vw - 120);
    if (wantsLeft && r.left - GAP - w > MARGIN) {
      tip.style.left = `${Math.round(r.left - GAP - w)}px`;
      tip.style.top = `${Math.round(Math.min(Math.max(r.top + r.height / 2 - h / 2, MARGIN), vh - h - MARGIN))}px`;
      tip.style.setProperty('--arrow-y', `${Math.round(r.top + r.height / 2 - parseFloat(tip.style.top))}px`);
      tip.classList.add('side');
      requestAnimationFrame(() => tip.classList.add('on'));
      return;
    }
    const above = r.bottom + GAP + h > vh - MARGIN && r.top - GAP - h > MARGIN;
    const left = Math.min(Math.max(r.left + r.width / 2 - w / 2, MARGIN), vw - w - MARGIN);
    const top = above ? r.top - GAP - h : r.bottom + GAP;
    tip.style.left = `${Math.round(left)}px`;
    tip.style.top = `${Math.round(top)}px`;
    // the arrow points at the element's centre even when the card is shifted to stay on screen
    tip.style.setProperty('--arrow-x', `${Math.round(Math.min(Math.max(r.left + r.width / 2 - left, 12), w - 12))}px`);
    tip.classList.toggle('above', above);
    requestAnimationFrame(() => tip.classList.add('on'));
  }

  private hide(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    this.target = null;
    if (this.tip) {
      this.tip.classList.remove('on');
      this.tip.style.display = 'none';
    }
  }

  private element(): HTMLDivElement {
    if (!this.tip) {
      this.tip = this.doc.createElement('div');
      this.tip.className = 'app-tip';
      this.tip.setAttribute('role', 'tooltip');
      this.doc.body.append(this.tip);
    }
    return this.tip;
  }
}

/** The element with a tooltip an event happened in. */
function titled(e: Event): HTMLElement | null {
  return ((e.target as Element | null)?.closest?.('[title], [data-tip]') as HTMLElement | null | undefined) ?? null;
}
