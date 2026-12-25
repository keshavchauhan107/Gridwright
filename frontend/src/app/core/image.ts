// Client-side preparation of chat photos before upload.

export const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
export const MAX_PHOTOS = 4;
/** Longest side sent to the model; phone photos are much larger and cost tokens without adding detail. */
const MAX_SIDE = 2000;

/**
 * Returns the image to upload: small images unchanged, large ones scaled down to MAX_SIDE and re-encoded
 * as JPEG (PNG drawings keep their type so lines stay sharp). GIFs are never re-encoded (animation).
 */
export async function prepareImage(file: File): Promise<Blob> {
  if (file.type === 'image/gif') return file;
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    return file; // let the server report an unreadable image
  }
  const scale = Math.min(1, MAX_SIDE / Math.max(bitmap.width, bitmap.height));
  if (scale === 1 && file.size <= MAX_IMAGE_BYTES / 2) {
    bitmap.close();
    return file;
  }
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext('2d')!.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  const type = file.type === 'image/png' ? 'image/png' : 'image/jpeg';
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, type, 0.88));
  return blob && blob.size < file.size ? blob : file;
}

/** File name matching the (possibly re-encoded) blob type. */
export function uploadName(file: File, blob: Blob): string {
  if (blob === file || blob.type === file.type) return file.name;
  return file.name.replace(/\.[^.]+$/, '') + '.jpg';
}
