import { describe, expect, it } from 'vitest';

import { PNG_DIAGRAM_KEYWORD, embedDiagramInPng, readDiagramFromPng } from '../../../src/lib/core/lib/png-embed';
import type { DiagramFile } from '../../../src/lib/core/model';

/** The smallest valid PNG: 1x1, one white pixel. */
const PIXEL = Uint8Array.from(
  atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGP4DwABAQEAG7buVgAAAABJRU5ErkJggg=='),
  (c) => c.charCodeAt(0),
);

const DOC = {
  version: '1',
  meta: { title: 'Feeder ±1 — ü', gridplan: { format: 'gridplan.sld', format_version: '2.0.0' } },
  elements: [{ id: 'cb1', kind: 'breaker', name: 'CB-1', params: { In: 1250 }, state: { open: true } }],
  buses: [],
  junctions: [],
  wires: [],
  layout: { cb1: { at: [10, 20] } },
} as unknown as DiagramFile;

function chunks(png: Uint8Array): string[] {
  const view = new DataView(png.buffer, png.byteOffset, png.byteLength);
  const out: string[] = [];
  for (let at = 8; at + 12 <= png.length; at += 12 + view.getUint32(at)) {
    out.push(String.fromCharCode(...png.subarray(at + 4, at + 8)));
  }
  return out;
}

describe('png-embed', () => {
  it('a PNG carries its diagram and gives it back exactly', async () => {
    const png = await embedDiagramInPng(PIXEL, DOC);
    expect(chunks(png)).toEqual(['IHDR', 'IDAT', 'iTXt', 'IEND']);
    expect(await readDiagramFromPng(png)).toEqual(DOC);
    expect(new TextDecoder('latin1').decode(png).includes(PNG_DIAGRAM_KEYWORD)).toBe(true);
  });

  it('embedding again replaces the diagram instead of adding a second one', async () => {
    const once = await embedDiagramInPng(PIXEL, DOC);
    const other = { ...DOC, layout: { cb1: { at: [99, 1] } } } as unknown as DiagramFile;
    const twice = await embedDiagramInPng(once, other);
    expect(chunks(twice).filter((c) => c === 'iTXt')).toHaveLength(1);
    expect((await readDiagramFromPng(twice))?.layout).toEqual({ cb1: { at: [99, 1] } });
  });

  it('a picture without a diagram, or no PNG at all, gives null', async () => {
    expect(await readDiagramFromPng(PIXEL)).toBeNull();
    expect(await readDiagramFromPng(new TextEncoder().encode('<svg/>'))).toBeNull();
    await expect(embedDiagramInPng(new Uint8Array([1, 2, 3]), DOC)).rejects.toThrow('not a PNG');
  });
});
