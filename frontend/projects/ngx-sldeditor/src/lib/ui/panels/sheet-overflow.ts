/**
 * Pure helper behind the sheet inspector's "part of the drawing runs past the
 * frame" warning. Lived inside `components/SheetInspector.tsx` in the React
 * original; moved here so it is testable without Angular
 * (`tests/core/components/sheet-overflow.test.ts`).
 */

import type { InternalModel } from '../../core/compiler/internal-model';
import { targetBox } from '../../core/health/present';
import { annotationBBox } from '../../core/lib/annotation-geom';
import { sheetContentArea, sheetRect, type DiagramFile, type Sheet } from '../../core/model';

type Box = { minX: number; minY: number; maxX: number; maxY: number };

/**
 * Slack (world units) before something counts as outside the content area.
 * `fitSheet` rounds the frame's position to whole units, so a drawing it has
 * just fitted can sit half a unit past the edge — the warning must not
 * survive the button that is meant to clear it.
 */
const OVERFLOW_TOLERANCE = 1;

/**
 * Ids of the devices, buses, junctions and annotations that touch this sheet
 * but are not wholly inside its content area (inside the inner border, above
 * the title-block band) — what would print cut off or under the title block.
 *
 * "Touch" = the box overlaps the sheet's outer border, the same test
 * `fitSheet` uses to decide what to fit, so pressing it clears this list.
 * Things entirely outside the sheet belong to another sheet, or to none.
 */
export function sheetOverflowIds(d: DiagramFile, internal: InternalModel, sheet: Sheet): string[] {
  const r = sheetRect(sheet);
  const a = sheetContentArea(sheet);
  const overlaps = (b: Box) =>
    b.maxX >= r.x && b.minX <= r.x + r.w && b.maxY >= r.y && b.minY <= r.y + r.h;
  const within = (b: Box) =>
    b.minX >= a.x - OVERFLOW_TOLERANCE &&
    b.minY >= a.y - OVERFLOW_TOLERANCE &&
    b.maxX <= a.x + a.w + OVERFLOW_TOLERANCE &&
    b.maxY <= a.y + a.h + OVERFLOW_TOLERANCE;
  const out: string[] = [];
  for (const id of [...internal.elements.keys(), ...internal.buses.keys(), ...internal.junctions.keys()]) {
    const b = targetBox(internal, id);
    if (b && overlaps(b) && !within(b)) out.push(id);
  }
  for (const ann of d.annotations ?? []) {
    const b = annotationBBox(ann);
    if (overlaps(b) && !within(b)) out.push(ann.id);
  }
  return out;
}
