/**
 * Pure chrome helpers lifted out of the original FloatingToolbar /
 * ViewToolbar (tool presentation on circuit diagrams, the tool hint, zoom and
 * label-size ladders, layout-action enablement, tooltip wrapping). The
 * presentation cases mirror the original's `tests/components/rail-tool.test.tsx`.
 */

import { describe, expect, it } from 'vitest';
import { Equal, Minus } from 'lucide';
import {
  BAR_TOOLS,
  DRAWING_TOOLS,
  layoutActions,
  nextLabelSize,
  nextZoomIn,
  nextZoomOut,
  presentTool,
  toolHint,
  wrap,
  type ToolHintInput,
} from '../../../src/lib/ui/chrome/chrome-logic';

const base: ToolHintInput = {
  activeTool: 'select',
  placeKind: null,
  placeFrom: false,
  wireFrom: false,
  busbarStart: false,
  circuit: false,
  hasSelection: false,
  editingAnnotation: false,
  annSelKind: null,
};

describe('tool presentation', () => {
  it('splits the bar from the drawing cluster in the original order', () => {
    expect(BAR_TOOLS.map((d) => d.id)).toEqual(['select', 'pan', 'busbar', 'junction', 'place', 'wire']);
    expect(DRAWING_TOOLS.map((d) => d.hotkey)).toEqual(['T', 'F', 'O', 'L', 'D']);
  });

  it('shows the busbar as the Rail tool on a circuit diagram', () => {
    const bus = BAR_TOOLS.find((d) => d.id === 'busbar')!;
    const rail = presentTool(bus, true);
    expect(rail.labelKey).toBe('tool.rail');
    expect(rail.descriptionKey).toBe('tool.railHint');
    expect(rail.icon).toBe(Equal);
    expect(rail.hotkey).toBe('B');
    expect(rail.switchTo).toBe('busbar');
  });

  it('keeps the single-line busbar exactly as it was', () => {
    const bus = BAR_TOOLS.find((d) => d.id === 'busbar')!;
    expect(presentTool(bus, false)).toBe(bus);
    expect(bus.icon).toBe(Minus);
  });

  it('wire and place hints say rail on a circuit diagram', () => {
    const wire = presentTool(BAR_TOOLS.find((d) => d.id === 'wire')!, true);
    const place = presentTool(BAR_TOOLS.find((d) => d.id === 'place')!, true);
    expect(wire.descriptionKey).toBe('tool.wireHintCircuit');
    expect(place.descriptionKey).toBe('tool.placeHintCircuit');
  });
});

describe('tool hint', () => {
  it('editing an annotation overrides everything', () => {
    expect(toolHint({ ...base, editingAnnotation: true, activeTool: 'wire' })).toEqual({
      text: 'mode.annEditing',
      cancel: null,
    });
  });

  it('select: empty vs selection, Esc only with a selection', () => {
    expect(toolHint(base)).toEqual({ text: 'mode.selectEmpty', cancel: null });
    expect(toolHint({ ...base, hasSelection: true })).toEqual({
      text: 'mode.selectWithSel',
      cancel: 'mode.escSelect',
    });
  });

  it('a solo annotation says it is editable', () => {
    expect(toolHint({ ...base, annSelKind: 'table' })?.text).toBe('mode.annTableSel');
    expect(toolHint({ ...base, annSelKind: 'text' })?.text).toBe('mode.annTextSel');
    expect(toolHint({ ...base, annSelKind: 'rect' })?.text).toBe('mode.annShapeSel');
  });

  it('pan has no cancel hint; drawing tools cancel with right-click / Esc', () => {
    expect(toolHint({ ...base, activeTool: 'pan' })).toEqual({ text: 'mode.pan', cancel: null });
    expect(toolHint({ ...base, activeTool: 'table' })).toEqual({ text: 'mode.table', cancel: 'mode.escOther' });
  });

  it('bus and wire hints follow the drag state and the drawing type', () => {
    expect(toolHint({ ...base, activeTool: 'busbar' })?.text).toBe('mode.busInit');
    expect(toolHint({ ...base, activeTool: 'busbar', circuit: true, busbarStart: true })?.text).toBe(
      'mode.railDragging',
    );
    expect(toolHint({ ...base, activeTool: 'wire' })?.text).toBe('mode.wireInit');
    expect(toolHint({ ...base, activeTool: 'wire', wireFrom: true, circuit: true })?.text).toBe(
      'mode.wireDraggingCircuit',
    );
  });

  it('place: no kind, from terminal, normal', () => {
    expect(toolHint({ ...base, activeTool: 'place' })?.text).toBe('mode.placeNoKind');
    expect(toolHint({ ...base, activeTool: 'place', placeKind: 'breaker', placeFrom: true })?.text).toBe(
      'mode.placeFromTerm',
    );
    expect(toolHint({ ...base, activeTool: 'place', placeKind: 'breaker', circuit: true })?.text).toBe(
      'mode.placeNormalCircuit',
    );
  });
});

describe('ladders', () => {
  it('zoom steps', () => {
    expect(nextZoomIn(1)).toBe(1.25);
    expect(nextZoomIn(8)).toBe(8);
    expect(nextZoomOut(1)).toBe(0.75);
    expect(nextZoomOut(0.1)).toBe(0.05);
    expect(nextZoomOut(0.02)).toBe(0.02);
    expect(nextZoomIn(1.1)).toBe(1.25);
  });

  it('label sizes', () => {
    expect(nextLabelSize(7, 1)).toBe(8);
    expect(nextLabelSize(7, -1)).toBe(6);
    expect(nextLabelSize(32, 1)).toBe(32);
    expect(nextLabelSize(5, -1)).toBe(5);
  });
});

describe('layout actions', () => {
  it('derives every disabled condition', () => {
    const a = layoutActions(
      { version: '1', elements: [{ id: 'Q1', kind: 'breaker' }, { id: 'Q2', kind: 'breaker' }], layout: { Q1: { at: [0, 0] } } } as never,
      ['Q2'],
    );
    expect(a).toEqual({
      hasAnyElement: true,
      hasArrangedAny: true,
      hasGapsAll: true,
      hasSelection: true,
      selectionHasArranged: false,
      selectionHasGaps: true,
    });
  });
});

describe('tooltip wrapping', () => {
  it('wraps words without losing any', () => {
    const s = 'Drag from a terminal, bus or junction; drop on empty space to create a junction';
    const out = wrap(s, 30);
    expect(out.split('\n').every((l) => l.length <= 30)).toBe(true);
    expect(out.replace(/\n/g, ' ')).toBe(s);
  });

  it('breaks CJK text by width', () => {
    const out = wrap('从端子母线接线柱拖出拖到空白处会自动新建接线柱拖到已有连线上可打接点', 20);
    expect(out.split('\n').length).toBeGreaterThan(1);
  });
});
