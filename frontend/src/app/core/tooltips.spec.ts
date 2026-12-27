import { TestBed } from '@angular/core/testing';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { Tooltips } from './tooltips';

describe('Tooltips', () => {
  const shown = () => {
    vi.advanceTimersByTime(1000);
    const tip = document.querySelector<HTMLElement>('.app-tip');
    return tip && tip.style.display !== 'none' ? tip.textContent : null;
  };
  const point = (type: string, on: Element, to: Element | null = null) =>
    on.dispatchEvent(new MouseEvent(type, { bubbles: true, relatedTarget: to }));
  let mic: HTMLButtonElement;
  let icon: Element;
  let other: Element;

  beforeEach(() => {
    vi.useFakeTimers();
    document.body.innerHTML = '<button title="Voice commands"><i></i></button><p></p>';
    [mic, icon, other] = ['button', 'i', 'p'].map((s) => document.querySelector(s)!) as [HTMLButtonElement, Element, Element];
    TestBed.inject(Tooltips).start();
  });
  afterEach(() => {
    vi.useRealTimers();
    document.body.innerHTML = '';
  });

  it('shows the title on hover instead of the browser', () => {
    point('pointerover', icon);
    expect(shown()).toBe('Voice commands');
    expect(mic.title).toBe('');
    point('pointerout', icon, other);
    expect(shown()).toBeNull();
  });

  it('does not come back over what a press has opened, until the pointer has left', () => {
    point('pointerover', icon);
    expect(shown()).toBe('Voice commands');
    point('pointerdown', icon);
    mic.focus();
    mic.title = 'Stop listening'; // what the button does now
    expect(shown()).toBeNull();
    point('pointerout', icon, mic); // the mouse moves a little
    point('pointerover', mic);
    expect(shown()).toBeNull();
    expect(mic.title).toBe(''); // and not the browser's either
    point('pointerout', mic, other);
    point('pointerover', mic);
    expect(shown()).toBe('Stop listening');
  });
});
