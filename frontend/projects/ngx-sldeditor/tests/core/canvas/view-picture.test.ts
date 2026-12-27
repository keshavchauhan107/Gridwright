/**
 * The picture an AI model gets of the diagram: the part that is on screen, and what is selected marked in it. A wrong
 * part or a shifted mark still gives a valid picture, of something the user did not ask about.
 *
 * @vitest-environment jsdom
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { viewPicture, visibleRegion } from '../../../src/lib/core/canvas/view-picture';
import type { ViewportApi } from '../../../src/lib/core/canvas/viewport';
import { setViewportApi } from '../../../src/lib/core/canvas/viewport-bus';
import { compile } from '../../../src/lib/core/compiler';

/** A canvas at (100, 50) of the page, 800 x 400, zoomed to 50 % and panned: world (0, 0) is at its (200, 100). */
const BOX = { left: 100, top: 50, right: 900, bottom: 450, width: 800, height: 400 };
const api = { screenToSvg: (x: number, y: number) => [(x - 100 - 200) / 0.5, (y - 50 - 100) / 0.5] } as unknown as ViewportApi;
const model = compile({ version: '1', elements: [{ id: 'QF1', kind: 'breaker' }], layout: { QF1: { at: [0, 0] } } });

describe('the part of the diagram on screen', () => {
  it('is the canvas in world units', () => {
    expect(visibleRegion(api, BOX)).toEqual({ x: -400, y: -200, w: 1600, h: 800 });
  });

  it('is nothing while the canvas has no size', () => {
    expect(visibleRegion(api, { ...BOX, right: 100, width: 0 })).toBeNull();
  });
});

describe('its picture', () => {
  const calls: unknown[][] = [];
  const ctx = {
    fillRect: (...a: number[]) => calls.push(['fill', ...a]),
    drawImage: (_img: unknown, ...a: number[]) => calls.push(['image', ...a]),
    strokeRect: (...a: number[]) => calls.push(['mark', ...a]),
  };
  let svg = '';

  beforeEach(() => {
    calls.length = 0;
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as unknown as null);
    vi.stubGlobal('URL', { createObjectURL: (blob: Blob) => ((svg = ''), void blob.text().then((t) => (svg = t)), 'blob:1'), revokeObjectURL: () => undefined });
    vi.stubGlobal('Image', class {
      onload: (() => void) | null = null;
      set src(_: string) {
        setTimeout(() => this.onload?.(), 5);
      }
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    setViewportApi(null);
    document.body.innerHTML = '';
  });

  function show(html: string): void {
    document.body.innerHTML = `<div class="ole-canvas-root">${html}</div>`;
    const rects = new Map([['ole-canvas-root', BOX], ['chosen', { ...BOX, left: 300, top: 150, width: 40, height: 20 }]]);
    for (const [name, rect] of rects) {
      const node = document.querySelector(`.${name}`);
      if (node) node.getBoundingClientRect = () => rect as DOMRect;
    }
    setViewportApi(api);
  }

  it('is what the canvas shows, with a box around what is selected', async () => {
    show('<i class="chosen" data-element-id="QF1" data-selected="true"></i><i data-element-id="QF2"></i>');
    const picture = await viewPicture(model, {}, 1200);
    expect([picture?.width, picture?.height]).toEqual([1200, 600]);
    expect(svg).toContain('viewBox="-400 -200 1600 800"');
    expect(calls).toEqual([
      ['fill', 0, 0, 1200, 600],
      ['image', 0, 0, 1200, 600],
      ['mark', (300 - 100 - 5) * 1.5, (150 - 50 - 5) * 1.5, 50 * 1.5, 30 * 1.5], // 1.5 picture pixels to one on screen
    ]);
  });

  it('is none without a canvas', async () => {
    expect(await viewPicture(model, {}, 1200)).toBeNull();
  });
});
