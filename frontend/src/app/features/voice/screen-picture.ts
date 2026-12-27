import type { WorkspaceStore } from '../../core/workspace.store';

/** The longer side of a picture in pixels: the models read text at this size, and a larger one only takes longer. */
const PICTURE_PX = 1280;
const JPEG_QUALITY = 0.85;
/** How long a view that is still loading gets to draw itself. */
export const PICTURE_WAIT_MS = 6000;
const RETRY_MS = 100;

/**
 * What the map or the diagram shows now, as a JPEG data URL for the voice agent (docs/voice-agent.md): only the network
 * view, not the chat, the panels or anything else of the window. Null when there is nothing to draw in time (a view
 * that does not load, a browser tab in the background).
 */
export async function screenPicture(store: WorkspaceStore): Promise<string | null> {
  const until = Date.now() + PICTURE_WAIT_MS;
  try {
    for (let left = PICTURE_WAIT_MS; left > 0; left = until - Date.now()) {
      const drawn = store.pictures[store.view()]?.(PICTURE_PX);
      const canvas = drawn && (await Promise.race([drawn, pause(left)]));
      if (canvas) return canvas.toDataURL('image/jpeg', JPEG_QUALITY);
      await pause(RETRY_MS);
    }
  } catch (err) {
    console.warn('no picture of the screen for the voice agent', err);
  }
  return null;
}

function pause(ms: number): Promise<null> {
  return new Promise((resolve) => setTimeout(() => resolve(null), ms));
}
