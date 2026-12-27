import { afterEach, describe, expect, it, vi } from 'vitest';

import { cameraProblem, clipOf, frame, sharpness, sheet, still } from './camera-capture';

/** A grey picture from its rows. */
function picture(rows: number[][]): Pick<ImageData, 'data' | 'width' | 'height'> {
  const grey = rows.flat();
  return { data: new Uint8ClampedArray(grey.flatMap((v) => [v, v, v, 255])), width: rows[0].length, height: rows.length };
}
/** Stripes of a width: the finer, the more detail. */
const stripes = (wide: number, dark = 0) => picture(Array.from({ length: 12 }, () => Array.from({ length: 24 }, (_, x) => (Math.floor(x / wide) % 2 ? dark : 255))));

describe('sharpness', () => {
  it('is less for a blurred picture, and none without any edge', () => {
    const lines = [255, 255, 0, 255, 255, 255, 0, 255, 255];
    const blurred = [255, 191, 128, 191, 255, 191, 128, 191, 255];
    const of = (row: number[]) => sharpness(picture(Array.from({ length: 6 }, () => row)));
    expect(of(lines)).toBeGreaterThan(3 * of(blurred));
    expect(sharpness(stripes(2))).toBeGreaterThan(sharpness(stripes(2, 128)));
    expect(sharpness(stripes(24))).toBe(0);
    expect(sharpness(picture([[0, 255]]))).toBe(0); // too small to tell
  });
});

describe('clipOf', () => {
  /** Two frames a second from `from` to `to` seconds; only those in `sharp` are. */
  const kept = (from: number, to: number, sharp: number[] = []) =>
    Array.from({ length: (to - from) * 2 + 1 }, (_, i) => from + i / 2).map((s) => ({ at: s * 1000, detail: sharp.includes(s) ? 9 : 1 }));
  const seconds = (frames: { at: number }[]) => frames.map((f) => f.at / 1000);

  it('is of the seconds before the words ended, however long the answer took', () => {
    const frames = seconds(clipOf(kept(0, 30), 20_000));
    expect(frames).toHaveLength(6);
    expect(Math.min(...frames)).toBeGreaterThan(14);
    expect(Math.max(...frames)).toBeLessThanOrEqual(21);
    expect(frames).toEqual([...frames].sort((a, b) => a - b));
  });

  it('takes the sharpest frame of each part', () => {
    const sharp = [15, 16, 17.5, 18.5, 20, 21];
    expect(seconds(clipOf(kept(0, 30, sharp), 20_000))).toEqual(sharp);
  });

  it('takes the latest ones when the camera came on with the words, or they are long past', () => {
    expect(seconds(clipOf(kept(10, 12), 9000))).toEqual([10, 10.5, 11, 11.5, 12]);
    const late = seconds(clipOf(kept(60, 90), 20_000));
    expect(late).toHaveLength(6);
    expect(Math.min(...late)).toBeGreaterThanOrEqual(84);
    expect(clipOf([], 1000)).toEqual([]);
  });
});

describe('pictures', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });
  /** Canvases that remember what was drawn on them; `detail` of the frames, one after the other. */
  function canvases(...details: number[]) {
    const drawn: { canvas: HTMLCanvasElement; args: unknown[]; frame: number }[] = [];
    const texts: unknown[][] = [];
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (this: HTMLCanvasElement) {
      const frame = drawn.length;
      return {
        drawImage: (...args: unknown[]) => drawn.push({ canvas: this, args, frame }),
        getImageData: () => stripes(2, 255 - (details[drawn.length - 1] ?? 0)),
        fillRect: () => undefined,
        fillText: (...args: unknown[]) => texts.push(args),
      } as unknown as CanvasRenderingContext2D;
    } as never);
    return { drawn, texts };
  }
  const video = (videoWidth: number, videoHeight: number) => ({ videoWidth, videoHeight }) as HTMLVideoElement;

  it('a frame keeps its shape and is never enlarged', () => {
    canvases();
    const size = (c: HTMLCanvasElement | null) => c && [c.width, c.height];
    expect(size(frame(video(1920, 1080), 1280))).toEqual([1280, 720]);
    expect(size(frame(video(720, 1280), 640))).toEqual([360, 640]);
    expect(size(frame(video(640, 480), 1280))).toEqual([640, 480]);
    expect(frame(video(0, 0), 1280)).toBeNull(); // no picture yet
  });

  it('a still is the sharpest of a few', async () => {
    vi.useFakeTimers();
    const { drawn } = canvases(40, 90, 200, 60, 20);
    const taken = still(video(1280, 720), 1280);
    await vi.advanceTimersByTimeAsync(1000);
    expect(drawn).toHaveLength(5);
    expect(await taken).toBe(drawn[2].canvas);
    const none = still(video(0, 0), 1280);
    await vi.advanceTimersByTimeAsync(1000);
    expect(await none).toBeNull();
  });

  it('a clip is one picture: its frames in rows of three, numbered', async () => {
    const { drawn, texts } = canvases();
    const close = vi.fn();
    vi.stubGlobal('createImageBitmap', async () => ({ width: 640, height: 360, close }));
    const canvas = await sheet([1, 2, 3, 4, 5].map(() => new Blob()));
    expect([canvas!.width, canvas!.height]).toEqual([1920, 720]);
    expect(drawn.map((d) => d.args.slice(1, 3))).toEqual([[0, 0], [640, 0], [1280, 0], [0, 360], [640, 360]]);
    expect(texts.map((t) => t[0])).toEqual(['1', '2', '3', '4', '5']);
    expect(close).toHaveBeenCalledTimes(5);
    expect((await sheet([new Blob()]))!.width).toBe(640);
    expect(await sheet([])).toBeNull();
  });
});

describe('cameraProblem', () => {
  it('says what to do about it', () => {
    expect(cameraProblem({ name: 'NotAllowedError' })).toContain('Allow it for this site');
    expect(cameraProblem({ name: 'NotFoundError' })).toContain('No camera was found');
    expect(cameraProblem({ name: 'NotReadableError' })).toContain('in use by another app');
    expect(cameraProblem(new Error('odd'))).toBe('The camera could not be started (odd).');
    expect(cameraProblem(null)).toBe('The camera could not be started (unknown error).');
  });
});
