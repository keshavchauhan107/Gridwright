import type { Map as MlMap } from 'maplibre-gl';

/** How long a picture waits for the map to stand still and for its tiles; then it is taken as the map is. */
export const SETTLE_MS = 2500;

/**
 * What the map shows, at most `px` pixels on its longer side, once it stands still. Its canvas can only be read in the
 * frame that has just drawn it, which is when MapLibre sends `idle` and `render`.
 */
export function mapPicture(map: MlMap, px: number): Promise<HTMLCanvasElement | null> {
  return new Promise((resolve) => {
    const take = () => {
      clearTimeout(timer);
      map.off('idle', take);
      resolve(copyOf(map.getCanvas(), px));
    };
    const timer = setTimeout(() => {
      map.off('idle', take);
      map.once('render', take);
      map.triggerRepaint();
    }, SETTLE_MS);
    map.once('idle', take);
    map.triggerRepaint();
  });
}

function copyOf(source: HTMLCanvasElement, px: number): HTMLCanvasElement | null {
  const scale = Math.min(1, px / Math.max(source.width, source.height, 1));
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(source.width * scale);
  canvas.height = Math.round(source.height * scale);
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  ctx.fillStyle = '#ffffff'; // where the map draws nothing it is see-through
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(source, 0, 0, canvas.width, canvas.height);
  return canvas;
}
