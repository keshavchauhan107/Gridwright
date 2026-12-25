import { describe, expect, it } from 'vitest';

import { PanZoom } from './pan-zoom';

function svg(width: number, height: number): SVGSVGElement {
  return {
    getBoundingClientRect: () => ({ width, height }),
    getScreenCTM: () => null,
  } as unknown as SVGSVGElement;
}

describe('PanZoom', () => {
  it('resets to the home box', () => {
    const pz = new PanZoom();
    pz.reset([0, 0, 1000, 500]);
    pz.viewBox.set([10, 10, 20, 20]);
    pz.reset();
    expect(pz.attr()).toBe('0 0 1000 500');
  });

  it('pans by dragging and treats a short drag as a click', () => {
    const pz = new PanZoom();
    pz.reset([0, 0, 1000, 500]);
    const el = svg(500, 250); // 2 units per pixel
    pz.down({ button: 0, clientX: 100, clientY: 100 } as PointerEvent);
    pz.move({ clientX: 102, clientY: 101 } as PointerEvent, el);
    pz.up();
    expect(pz.dragged).toBe(false);
    expect(pz.attr()).toBe('0 0 1000 500');

    pz.down({ button: 0, clientX: 100, clientY: 100 } as PointerEvent);
    pz.move({ clientX: 150, clientY: 80 } as PointerEvent, el);
    pz.up();
    expect(pz.dragged).toBe(true);
    expect(pz.viewBox()).toEqual([-100, 40, 1000, 500]);
  });
});
