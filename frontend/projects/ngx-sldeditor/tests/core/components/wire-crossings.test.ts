import { describe, expect, it } from 'vitest';
import { crossPoint, gapPath, GAP_HALF, type Pt } from '../../../src/lib/ui/canvas/layers/wire-crossings';

describe('wire crossings (WireLayer helpers)', () => {
  it('finds a strictly interior crossing', () => {
    expect(crossPoint([0, 10], [20, 10], [10, 0], [10, 20])).toEqual([10, 10]);
  });

  it('ignores parallel segments and shared endpoints', () => {
    expect(crossPoint([0, 0], [10, 0], [0, 5], [10, 5])).toBeNull();
    expect(crossPoint([0, 0], [10, 0], [10, 0], [10, 10])).toBeNull();
  });

  it('opens a 2·GAP_HALF gap at each cut', () => {
    const path: Pt[] = [
      [0, 0],
      [40, 0],
    ];
    const out = gapPath(path, new Map([[0, [[20, 0] as Pt]]]));
    expect(out).toEqual([
      [
        [0, 0],
        [20 - GAP_HALF, 0],
      ],
      [
        [20 + GAP_HALF, 0],
        [40, 0],
      ],
    ]);
  });

  it('leaves an uncut path whole', () => {
    const path: Pt[] = [
      [0, 0],
      [10, 0],
      [10, 10],
    ];
    expect(gapPath(path, new Map())).toEqual([path]);
  });
});
