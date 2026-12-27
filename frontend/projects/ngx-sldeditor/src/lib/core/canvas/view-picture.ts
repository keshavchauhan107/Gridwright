/**
 * A picture of what the canvas shows now, for someone who cannot see the screen: an AI model that is asked about the
 * drawing. It is drawn from the model, as an export is, so toolbars and panels are not in it; what is selected gets a
 * blue box, since an export leaves the selection out. (ngx-sldeditor addition.)
 */

import type { InternalModel } from '../compiler';
import { drawRegion, type ExportOptions } from '../lib/export-image';
import type { ExportRegion } from '../lib/export-sheets';
import { getCanvasRoot } from './fit-to-content';
import type { ViewportApi } from './viewport';
import { getViewportApi } from './viewport-bus';

const SELECTED = ['element', 'wire', 'annotation'].map((kind) => `[data-${kind}-id][data-selected="true"]`).join(', ');
const MARK_COLOR = '#1c7ed6';
/** Between a selected symbol and its box, in screen px. */
const MARK_GAP_PX = 5;

type Box = Pick<DOMRect, 'left' | 'top' | 'right' | 'bottom' | 'width' | 'height'>;

/** The part of the drawing a canvas with this client rect shows, in world units; null while it has no size. */
export function visibleRegion(api: Pick<ViewportApi, 'screenToSvg'>, box: Box): ExportRegion | null {
  if (!(box.width > 0 && box.height > 0)) return null;
  const [x, y] = api.screenToSvg(box.left, box.top);
  const [right, bottom] = api.screenToSvg(box.right, box.bottom);
  return { x, y, w: right - x, h: bottom - y };
}

/** The visible part of the diagram, `px` pixels on its longer side; null while the canvas is not on screen. */
export async function viewPicture(model: InternalModel, opts: ExportOptions, px: number): Promise<HTMLCanvasElement | null> {
  const api = getViewportApi();
  const root = getCanvasRoot();
  if (!api || !root) return null;
  const box = root.getBoundingClientRect();
  const region = visibleRegion(api, box);
  if (!region) return null;
  const marked = Array.from(root.querySelectorAll(SELECTED), (node) => node.getBoundingClientRect());
  const canvas = await drawRegion(model, { ...opts, region }, px);
  const ctx = canvas.getContext('2d');
  if (ctx) {
    const k = canvas.width / box.width;
    ctx.strokeStyle = MARK_COLOR;
    ctx.lineWidth = 2 * k;
    for (const r of marked) {
      const gap = MARK_GAP_PX;
      ctx.strokeRect((r.left - box.left - gap) * k, (r.top - box.top - gap) * k, (r.width + 2 * gap) * k, (r.height + 2 * gap) * k);
    }
  }
  return canvas;
}

/** Resolves when a diagram that was just put in, or framed, has been drawn. Never in a tab nobody looks at. */
export function nextFrames(): Promise<void> {
  return new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
}
