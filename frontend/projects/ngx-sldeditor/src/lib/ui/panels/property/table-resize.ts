/**
 * Pure helpers of the table-annotation inspector (moved verbatim out of the
 * React original's `PropertyPanel.tsx`).
 */

import type { TableAnnotation } from '../../../core/model';
import {
  makeTableBody,
  TABLE_DEFAULT_CELL_H,
  TABLE_DEFAULT_CELL_W,
} from '../../../core/lib/annotation-geom';

/** Grow/shrink table rows from the end, preserving existing cell content. */
export function resizeTableRows(
  tb: TableAnnotation,
  n: number,
): Pick<TableAnnotation, 'rowHeights' | 'cells'> {
  const cols = tb.colWidths.length;
  const lastH = tb.rowHeights[tb.rowHeights.length - 1] ?? TABLE_DEFAULT_CELL_H;
  const rowHeights = tb.rowHeights.slice(0, n);
  while (rowHeights.length < n) rowHeights.push(lastH);
  const cells = tb.cells.slice(0, n).map((r) => [...r]);
  while (cells.length < n) cells.push(makeTableBody(cols, 1).cells[0]);
  return { rowHeights, cells };
}

/** Grow/shrink table columns from the end, preserving existing content. */
export function resizeTableCols(
  tb: TableAnnotation,
  n: number,
): Pick<TableAnnotation, 'colWidths' | 'cells'> {
  const lastW = tb.colWidths[tb.colWidths.length - 1] ?? TABLE_DEFAULT_CELL_W;
  const colWidths = tb.colWidths.slice(0, n);
  while (colWidths.length < n) colWidths.push(lastW);
  const cells = tb.cells.map((row) => {
    const next = row.slice(0, n);
    while (next.length < n) next.push('');
    return next;
  });
  return { colWidths, cells };
}
