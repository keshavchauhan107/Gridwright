/**
 * A PNG that carries its diagram. The exported picture keeps the `DiagramFile` it was drawn from in a standard
 * compressed text chunk (`iTXt`, keyword {@link PNG_DIAGRAM_KEYWORD}), the way diagrams.net keeps its XML in
 * exported PNGs. Image viewers ignore the chunk; a reader that knows it (the platform's `gridwright-vision`, or
 * {@link readDiagramFromPng} here) gets the drawing back exactly instead of reading pixels.
 *
 * Copying the picture to the clipboard or taking a screenshot drops the chunk: those are read from their pixels.
 */
import type { DiagramFile } from '../model';

export const PNG_DIAGRAM_KEYWORD = 'gridplan.sld';
const SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];

let crcTable: Uint32Array | null = null;

function crc32(bytes: Uint8Array): number {
  if (!crcTable) {
    crcTable = new Uint32Array(256);
    for (let n = 0; n < 256; n++) {
      let c = n;
      for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
      crcTable[n] = c >>> 0;
    }
  }
  let c = 0xffffffff;
  for (const b of bytes) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

async function transform(data: Uint8Array, stream: CompressionStream | DecompressionStream): Promise<Uint8Array> {
  const out = new Blob([data as BlobPart]).stream().pipeThrough(stream as unknown as TransformStream<Uint8Array, Uint8Array>);
  return new Uint8Array(await new Response(out).arrayBuffer());
}

function isPng(bytes: Uint8Array): boolean {
  return bytes.length > 8 && SIGNATURE.every((b, i) => bytes[i] === b);
}

/** The `iTXt` chunk holding `diagram` (UTF-8 JSON, zlib-compressed). */
export async function diagramChunk(diagram: DiagramFile): Promise<Uint8Array> {
  const enc = new TextEncoder();
  const text = await transform(enc.encode(JSON.stringify(diagram)), new CompressionStream('deflate'));
  const keyword = enc.encode(PNG_DIAGRAM_KEYWORD);
  // keyword \0, compression flag 1, method 0, language tag "" \0, translated keyword "" \0, text
  const data = new Uint8Array(keyword.length + 5 + text.length);
  data.set(keyword, 0);
  let i = keyword.length;
  data[i++] = 0;
  data[i++] = 1;
  data[i++] = 0;
  data[i++] = 0;
  data[i++] = 0;
  data.set(text, i);
  const chunk = new Uint8Array(12 + data.length);
  const view = new DataView(chunk.buffer);
  view.setUint32(0, data.length);
  chunk.set(enc.encode('iTXt'), 4);
  chunk.set(data, 8);
  view.setUint32(8 + data.length, crc32(chunk.subarray(4, 8 + data.length)));
  return chunk;
}

/** `png` with `diagram` embedded just before its end (an existing diagram chunk is replaced). */
export async function embedDiagramInPng(png: Uint8Array, diagram: DiagramFile): Promise<Uint8Array> {
  if (!isPng(png)) throw new Error('not a PNG');
  const parts: Uint8Array[] = [png.subarray(0, 8)];
  const chunk = await diagramChunk(diagram);
  const view = new DataView(png.buffer, png.byteOffset, png.byteLength);
  let at = 8;
  while (at + 12 <= png.length) {
    const len = view.getUint32(at);
    const type = String.fromCharCode(...png.subarray(at + 4, at + 8));
    const end = at + 12 + len;
    if (type === 'IEND') parts.push(chunk);
    if (!(type === 'iTXt' && keywordOf(png.subarray(at + 8, at + 8 + len)) === PNG_DIAGRAM_KEYWORD)) {
      parts.push(png.subarray(at, end));
    }
    at = end;
  }
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0;
  for (const p of parts) {
    out.set(p, o);
    o += p.length;
  }
  return out;
}

function keywordOf(data: Uint8Array): string {
  const zero = data.indexOf(0);
  return new TextDecoder('latin1').decode(data.subarray(0, zero < 0 ? data.length : zero));
}

/** The diagram a PNG carries, or null (a screenshot, a picture from elsewhere). */
export async function readDiagramFromPng(png: Uint8Array): Promise<DiagramFile | null> {
  if (!isPng(png)) return null;
  const view = new DataView(png.buffer, png.byteOffset, png.byteLength);
  let at = 8;
  while (at + 12 <= png.length) {
    const len = view.getUint32(at);
    const type = String.fromCharCode(...png.subarray(at + 4, at + 8));
    const data = png.subarray(at + 8, at + 8 + len);
    if (type === 'iTXt' && keywordOf(data) === PNG_DIAGRAM_KEYWORD) {
      let i = data.indexOf(0) + 1;
      const compressed = data[i] === 1;
      i += 2;
      i = data.indexOf(0, i) + 1; // language tag
      i = data.indexOf(0, i) + 1; // translated keyword
      let text = data.subarray(i);
      if (compressed) text = await transform(text, new DecompressionStream('deflate'));
      return JSON.parse(new TextDecoder().decode(text)) as DiagramFile;
    }
    if (type === 'IEND') break;
    at += 12 + len;
  }
  return null;
}
