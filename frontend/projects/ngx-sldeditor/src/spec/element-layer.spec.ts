import { Component } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { createEditorStore } from '../lib/core/store';
import { SLD_EDITOR_STORE } from '../lib/ui/store/store-signal';
import { SldElementLayer } from '../lib/ui/canvas/layers/element-layer';
import type { DiagramFile } from '../lib/core/model';

const DIAGRAM: DiagramFile = {
  version: '1',
  elements: [
    { id: 'QF1', kind: 'breaker' },
    { id: 'X1', kind: 'no-such-kind' },
  ],
  layout: { QF1: { at: [100, 100] }, X1: { at: [200, 100] } },
};

@Component({
  imports: [SldElementLayer],
  template: `<svg><g sld-element-layer></g></svg>`,
})
class Host {}

describe('SldElementLayer', () => {
  function setup() {
    const store = createEditorStore();
    store.getState().setDiagram(DIAGRAM);
    TestBed.configureTestingModule({
      imports: [Host],
      providers: [{ provide: SLD_EDITOR_STORE, useValue: store }],
    });
    const fixture = TestBed.createComponent(Host);
    fixture.detectChanges();
    return { store, fixture, root: fixture.nativeElement as HTMLElement };
  }

  it('renders one SVG group per element with hit-test attributes', () => {
    const { root } = setup();
    const groups = root.querySelectorAll('.ole-element-layer > [data-element-id]');
    expect(groups.length).toBe(2);
    const qf1 = root.querySelector('[data-element-id="QF1"]')!;
    expect(qf1.namespaceURI).toBe('http://www.w3.org/2000/svg');
    expect(qf1.getAttribute('transform')).toBe('translate(100 100)');
    expect(qf1.querySelector('.ole-element-hit')).not.toBeNull();
    // The library symbol markup is written into the symbol group.
    expect(qf1.querySelectorAll('line, polyline').length).toBeGreaterThan(0);
  });

  it('marks unknown kinds with the placeholder', () => {
    const { root } = setup();
    expect(root.querySelector('[data-element-id="X1"]')!.classList).toContain('ole-element--unknown');
  });

  it('reflects selection as data-selected without re-creating symbol DOM', async () => {
    const { store, fixture, root } = setup();
    const before = root.querySelector('[data-element-id="QF1"] line');
    store.getState().setSelection(['QF1']);
    fixture.detectChanges();
    await fixture.whenStable();
    const qf1 = root.querySelector('[data-element-id="QF1"]')!;
    expect(qf1.getAttribute('data-selected')).toBe('true');
    expect(root.querySelector('[data-element-id="QF1"] line')).toBe(before);
  });
});
