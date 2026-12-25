import { describe, expect, it } from 'vitest';

import { TreeNode } from '../../core/models';
import { availability, prune } from './layers-panel.component';

const feeder = (code: string, extra: Partial<TreeNode> = {}): TreeNode => ({ level: 'feeder', code, name: code, children: [], ...extra });
const branch = (level: TreeNode['level'], code: string, children: TreeNode[]): TreeNode => ({ level, code, name: code, children });

describe('Network hierarchy grouping', () => {
  it('classifies feeders by where they can be drawn', () => {
    expect(availability(feeder('A', { has_map: true, has_sld: true }))).toBe('both');
    expect(availability(feeder('B', { has_map: true, has_sld: false }))).toBe('map');
    expect(availability(feeder('C', { has_map: false, has_sld: true }))).toBe('sld');
    // a server without the flags: by network mode
    expect(availability(feeder('D', { mode: 'geo' }))).toBe('both');
    expect(availability(feeder('E', { mode: 'schematic' }))).toBe('sld');
  });

  it('keeps only the branches that lead to kept feeders', () => {
    const tree = [
      branch('circle', 'C1', [
        branch('division', 'D1', [branch('sub_division', 'S1', [branch('substation', 'SS1', [feeder('F1', { mode: 'geo' })])])]),
        branch('division', 'D2', [branch('sub_division', 'S2', [branch('substation', 'SS2', [feeder('F2', { mode: 'schematic' })])])]),
      ]),
    ];
    const sldOnly = prune(tree, (f) => availability(f) === 'sld');
    expect(sldOnly.map((c) => c.children.map((d) => d.code))).toEqual([['D2']]);
    expect(prune(tree, () => false)).toEqual([]);
    expect(tree[0].children.length).toBe(2); // the input tree is not changed
  });
});
