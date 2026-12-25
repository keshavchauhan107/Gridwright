import { Component, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { SldViewerComponent } from '../lib/ui/viewer/sld-viewer.component';
import { createStaticTagSource } from '../lib/core/runtime/tag-source';
import { useEditorStore } from '../lib/core/store';
import type { DiagramFile } from '../lib/core/model';

const DIAGRAM: DiagramFile = {
  version: '1',
  elements: [
    { id: 'QF1', kind: 'breaker', name: '101' },
    { id: 'L1', kind: 'load' },
  ],
  wires: [{ id: 'w1', ends: ['QF1.t2', 'L1.t_top'] }],
  tags: [{ path: 'QF1/I', type: 'float', unit: 'A' }],
  bindings: [
    {
      target: 'QF1',
      prop: 'alarm',
      tag: 'QF1/health',
      mapping: { type: 'discrete', cases: [{ when: 'critical', out: 'fault' }], default: 'none' },
    },
    { target: 'QF1', prop: 'value', tag: 'QF1/I' },
    { target: 'L1', prop: 'visible', tag: 'L1/visible' },
  ],
};

@Component({
  imports: [SldViewerComponent],
  template: `<sld-viewer [diagram]="diagram" [tags]="tags" [selectedIds]="selected()" [fit]="false" />`,
})
class Host {
  diagram = DIAGRAM;
  tags = createStaticTagSource({ 'QF1/health': 'critical', 'QF1/I': 128.4, 'L1/visible': false });
  selected = signal<string[] | undefined>(undefined);
}

async function render() {
  TestBed.configureTestingModule({ imports: [Host] });
  const fixture = TestBed.createComponent(Host);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, root: fixture.nativeElement as HTMLElement };
}

describe('SldViewerComponent', () => {
  it('renders over a private store, never the editor singleton', async () => {
    const before = useEditorStore.getState().diagram;
    const { root } = await render();
    expect(root.querySelector('.ole-root.ole-viewer')).not.toBeNull();
    expect(root.querySelector('[data-element-id="QF1"]')).not.toBeNull();
    expect(useEditorStore.getState().diagram).toBe(before);
  });

  it('resolves bindings: alarm attribute, hidden symbol, value readout with unit', async () => {
    const { root } = await render();
    const qf1 = root.querySelector('.ole-element-layer > [data-element-id="QF1"]')!;
    expect(qf1.getAttribute('data-alarm')).toBe('fault');
    expect(root.querySelector('.ole-element-layer > [data-element-id="L1"]')).toBeNull();
    expect(root.querySelector('.ole-rt-value')?.textContent).toContain('A');
  });

  it('applies a controlled selection', async () => {
    const { root, fixture } = await render();
    fixture.componentInstance.selected.set(['QF1']);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(
      root.querySelector('.ole-element-layer > [data-element-id="QF1"]')!.getAttribute('data-selected'),
    ).toBe('true');
  });
});
