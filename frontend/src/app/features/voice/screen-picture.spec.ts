import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { View } from '../../core/models';
import type { WorkspaceStore } from '../../core/workspace.store';
import { PICTURE_WAIT_MS, screenPicture } from './screen-picture';

const JPEG = 'data:image/jpeg;base64,AAAA';
const canvas = { toDataURL: (type: string) => (type === 'image/jpeg' ? JPEG : '') } as unknown as HTMLCanvasElement;

describe('screenPicture', () => {
  let view: View;
  let pictures: WorkspaceStore['pictures'];
  const take = () => screenPicture({ view: () => view, pictures } as unknown as WorkspaceStore);

  beforeEach(() => {
    vi.useFakeTimers();
    view = 'geo';
    pictures = {};
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('is of the view on screen', async () => {
    const geo = vi.fn(async () => canvas);
    pictures = { geo, schematic: async () => null };
    expect(await take()).toBe(JPEG);
    expect(geo).toHaveBeenCalledWith(1280);
  });

  it('waits for a view that is still loading', async () => {
    view = 'schematic';
    const picture = take();
    await vi.advanceTimersByTimeAsync(1000);
    const schematic = vi.fn(async () => (schematic.mock.calls.length > 2 ? canvas : null)); // there, but without its diagram
    pictures.schematic = schematic;
    await vi.advanceTimersByTimeAsync(1000);
    expect(await picture).toBe(JPEG);
  });

  it('is none when the view does not get ready, does not answer or fails', async () => {
    const never = () => new Promise<null>(() => undefined);
    for (const [geo, wait] of [[undefined, PICTURE_WAIT_MS], [never, PICTURE_WAIT_MS], [async () => Promise.reject(new Error('lost')), 0]] as const) {
      vi.spyOn(console, 'warn').mockImplementation(() => undefined);
      pictures = { geo };
      const picture = take();
      await vi.advanceTimersByTimeAsync(wait + 200);
      expect(await picture).toBeNull();
    }
  });
});
