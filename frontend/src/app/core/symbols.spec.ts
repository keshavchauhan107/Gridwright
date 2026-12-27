import { describe, expect, it } from 'vitest';

import { DEVICE_ICONS, SYMBOLS, TOOLS, TOOL_GROUPS } from './symbols';
import { flatten } from './workspace.store';

describe('network tools catalogue', () => {
  it('contains only modelled tools, grouped, with unique ids', () => {
    expect(TOOL_GROUPS.map((g) => g.id)).toEqual(['source', 'lines', 'switchgear', 'transformers', 'loads', 'nodes']);
    expect(TOOLS.length).toBe(19);
    expect(new Set(TOOLS.map((t) => t.id)).size).toBe(TOOLS.length);
    for (const group of TOOL_GROUPS) for (const tool of group.tools) expect(tool.group).toBe(group.id);
  });

  it('gives every group, tool and device icon a symbol', () => {
    for (const group of TOOL_GROUPS) expect(SYMBOLS[group.icon]).toBeDefined();
    for (const tool of TOOLS) expect(tool.svg).toContain('<svg');
    for (const icon of Object.values(DEVICE_ICONS)) expect(SYMBOLS[icon]).toBeDefined();
  });

  it('ties every device and line tool to a device type and an equipment catalogue', () => {
    for (const tool of TOOLS.filter((t) => t.behaviour === 'device' || t.behaviour === 'line')) {
      expect(tool.deviceType).toBeTruthy();
      expect(tool.equipmentType).toBeTruthy();
    }
  });
});

describe('hierarchy flatten', () => {
  it('walks the tree depth-first', () => {
    const tree = [
      { level: 'region', code: 'R', name: 'R', children: [
        { level: 'sub_region', code: 'S', name: 'S', children: [{ level: 'feeder', code: 'F', name: 'F', children: [] }] },
      ] },
    ] as any;
    expect(flatten(tree).map((n) => n.code)).toEqual(['R', 'S', 'F']);
  });
});
