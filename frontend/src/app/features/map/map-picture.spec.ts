import type { Map as MlMap } from 'maplibre-gl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SETTLE_MS, mapPicture } from './map-picture';

/** A map that sends its events when the test says so; `readable`: its canvas is read in the frame that drew it. */
class FakeMap {
  readonly once = vi.fn((type: string, listener: () => void) => void this.listeners.push([type, listener]));
  readonly off = vi.fn((type: string, listener: () => void) => {
    this.listeners = this.listeners.filter(([t, l]) => t !== type || l !== listener);
  });
  readonly triggerRepaint = vi.fn();
  readonly canvas = { width: 2560, height: 1600 } as HTMLCanvasElement;
  readable = false;
  private listeners: [string, () => void][] = [];

  getCanvas(): HTMLCanvasElement {
    expect(this.readable).toBe(true);
    return this.canvas;
  }
  send(type: string): void {
    const due = this.listeners.filter(([t]) => t === type);
    this.listeners = this.listeners.filter(([t]) => t !== type);
    this.readable = true;
    due.forEach(([, listener]) => listener());
    this.readable = false;
  }
}

describe('mapPicture (what the voice agent sees of the map)', () => {
  const drawImage = vi.fn();

  beforeEach(() => {
    vi.useFakeTimers();
    drawImage.mockClear();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({ drawImage, fillRect: vi.fn() } as unknown as null);
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('is taken once the map stands still, no larger than asked for', async () => {
    const map = new FakeMap();
    const picture = mapPicture(map as unknown as MlMap, 1280);
    expect(map.triggerRepaint).toHaveBeenCalled(); // a map at rest draws nothing by itself
    map.send('render'); // still moving
    expect(drawImage).not.toHaveBeenCalled();
    map.send('idle');
    const canvas = await picture;
    expect([canvas?.width, canvas?.height]).toEqual([1280, 800]);
    expect(drawImage).toHaveBeenCalledExactlyOnceWith(map.canvas, 0, 0, 1280, 800);
    await vi.advanceTimersByTimeAsync(SETTLE_MS);
    map.send('render');
    expect(drawImage).toHaveBeenCalledTimes(1);
  });

  it('is taken as the map is when its tiles do not come', async () => {
    const map = new FakeMap();
    const picture = mapPicture(map as unknown as MlMap, 5000);
    await vi.advanceTimersByTimeAsync(SETTLE_MS);
    map.send('render');
    expect((await picture)?.width).toBe(2560); // never enlarged
    map.send('idle');
    expect(drawImage).toHaveBeenCalledTimes(1);
  });
});
