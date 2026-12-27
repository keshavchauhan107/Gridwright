/** Taking pictures of the camera (docs/voice-agent.md §11). All of it stays in this browser tab's memory. */

/** A still is the sharpest of this many frames: a hand that holds a sheet of paper is never quite still. */
const TRIES = 5;
const TRY_GAP_MS = 120;
/** This much of a frame is judged, at its own size: scaling it down would hide the blur. */
const JUDGED = { width: 480, height: 360 };

/** A clip: this many frames, spread over the seconds before the words ended (and a little after). */
const CLIP_FRAMES = 6;
const CLIP_MS = 6000;
const CLIP_AFTER_MS = 1000;
/** How long frames are kept: the voice agent may need that long to ask for them. */
export const KEEP_MS = 30_000;
/** The clip is one picture, because every model takes one: its frames side by side, numbered. */
const COLUMNS = 3;
export const CELL_PX = 640;

/** A frame of the last seconds, as a JPEG: half a minute of them is a few megabytes. */
export interface Kept {
  at: number;
  detail: number;
  image: Blob;
}

/** What a video shows now, at most `px` wide or high; null before its first picture. */
export function frame(video: HTMLVideoElement, px: number): HTMLCanvasElement | null {
  const { videoWidth: width, videoHeight: height } = video;
  if (!width || !height) return null;
  const scale = Math.min(1, px / Math.max(width, height));
  const canvas = canvasOf(Math.round(width * scale), Math.round(height * scale));
  canvas.getContext('2d')!.drawImage(video, 0, 0, canvas.width, canvas.height);
  return canvas;
}

/** The sharpest of a few frames of a video, or null when it shows nothing. */
export async function still(video: HTMLVideoElement, px: number): Promise<HTMLCanvasElement | null> {
  let best: { canvas: HTMLCanvasElement; detail: number } | null = null;
  for (let i = 0; i < TRIES; i++) {
    if (i) await pause(TRY_GAP_MS);
    const canvas = frame(video, px);
    if (!canvas) continue;
    const detail = detailOf(canvas);
    if (!best || detail > best.detail) best = { canvas, detail };
  }
  return best?.canvas ?? null;
}

/** {@link sharpness} of the middle of a frame, where what is shown is. */
export function detailOf(canvas: HTMLCanvasElement): number {
  const width = Math.min(canvas.width, JUDGED.width);
  const height = Math.min(canvas.height, JUDGED.height);
  return sharpness(canvas.getContext('2d')!.getImageData((canvas.width - width) >> 1, (canvas.height - height) >> 1, width, height));
}

/** How much fine detail a picture has (the variance of its Laplacian): of two of the same thing, the blurred one has less. */
export function sharpness({ data, width, height }: Pick<ImageData, 'data' | 'width' | 'height'>): number {
  const grey = new Float32Array(width * height);
  for (let i = 0; i < grey.length; i++) grey[i] = 0.299 * data[4 * i] + 0.587 * data[4 * i + 1] + 0.114 * data[4 * i + 2];
  let sum = 0;
  let squares = 0;
  let count = 0;
  for (let y = 1; y < height - 1; y++) {
    for (let x = 1; x < width - 1; x++) {
      const i = y * width + x;
      const edge = 4 * grey[i] - grey[i - 1] - grey[i + 1] - grey[i - width] - grey[i + width];
      sum += edge;
      squares += edge * edge;
      count++;
    }
  }
  return count ? squares / count - (sum / count) ** 2 : 0;
}

/**
 * The frames of a clip that ends with the words, at `until`: the sharpest of each part of those seconds. The latest ones
 * when there are hardly any from that time: the camera came on with these words, or they are too long ago.
 */
export function clipOf<T extends { at: number; detail: number }>(kept: readonly T[], until: number): T[] {
  let seconds = kept.filter((k) => k.at > until - CLIP_MS && k.at <= until + CLIP_AFTER_MS);
  if (seconds.length < 2) seconds = kept.slice(-2 * CLIP_FRAMES);
  const parts = Math.min(seconds.length, CLIP_FRAMES);
  const cut = (part: number) => Math.round((part * seconds.length) / parts);
  return Array.from({ length: parts }, (_, i) => seconds.slice(cut(i), cut(i + 1)).reduce((a, b) => (b.detail > a.detail ? b : a)));
}

/** Frames side by side, numbered in the order they were taken; null without any. */
export async function sheet(frames: readonly Blob[]): Promise<HTMLCanvasElement | null> {
  if (!frames.length) return null;
  const images = await Promise.all(frames.map((f) => createImageBitmap(f)));
  const { width, height } = images[0];
  const columns = Math.min(COLUMNS, images.length);
  const canvas = canvasOf(width * columns, height * Math.ceil(images.length / columns));
  const ctx = canvas.getContext('2d')!;
  ctx.font = `bold ${Math.round(height / 9)}px sans-serif`;
  ctx.textBaseline = 'top';
  images.forEach((image, i) => {
    const x = (i % columns) * width;
    const y = Math.floor(i / columns) * height;
    ctx.drawImage(image, x, y, width, height);
    image.close();
    ctx.fillStyle = '#000';
    ctx.fillRect(x, y, height / 7, height / 7);
    ctx.fillStyle = '#fff';
    ctx.fillText(String(i + 1), x + height / 28, y + height / 60);
  });
  return canvas;
}

/** A canvas as a JPEG file. */
export function jpeg(canvas: HTMLCanvasElement, quality: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', quality));
}

export function pause(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** Why the camera did not start, in the words the microphone's problems are told in (voice/audio-capture.ts). */
export function cameraProblem(err: { name?: string; message?: string } | null | undefined): string {
  switch (err?.name) {
    case 'NotAllowedError':
    case 'SecurityError':
      return 'Camera access is blocked. Allow it for this site in the browser (the icon in the address bar) and try again.';
    case 'NotFoundError':
    case 'OverconstrainedError':
      return 'No camera was found. Check that one is connected.';
    case 'NotReadableError':
      return 'The camera is in use by another app or could not be opened.';
    default:
      return `The camera could not be started (${err?.message || err?.name || 'unknown error'}).`;
  }
}

function canvasOf(width: number, height: number): HTMLCanvasElement {
  return Object.assign(document.createElement('canvas'), { width, height });
}
