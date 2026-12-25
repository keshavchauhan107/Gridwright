import { Component, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { SldEditorComponent } from '../lib/ui/editor/sld-editor.component';
import { SldInspectorSection } from '../lib/ui/editor/inspector-section.directive';
import { SldViewerComponent, type SldElementClick } from '../lib/ui/viewer/sld-viewer.component';
import { provideSldEditor, type SldEditorConfigInput } from '../lib/ui/config';
import { useEditorStore } from '../lib/core/store';
import type { DiagramFile, Underlay } from '../lib/core/model';

const DIAGRAM: DiagramFile = {
  version: '1',
  elements: [
    { id: 'QF1', kind: 'breaker', ref: 'breaker:QF1', equipment: { type: 'breaker', id: 'B630' }, params: { In: 630 } },
    { id: 'L1', kind: 'load' },
  ],
  wires: [{ id: 'w1', ends: ['QF1.t2', 'L1.t_top'], ref: 'section:S1', path: [[0, 20], [0, 80]] }],
  layout: { QF1: { at: [0, 0] }, L1: { at: [0, 100] } },
};

const UNDERLAY: Underlay = { href: 'data:image/png;base64,iVBORw0KGgo=', width: 200, height: 100, at: [-10, -20], scale: 0.5, opacity: 0.4 };

@Component({
  imports: [SldEditorComponent, SldInspectorSection],
  template: `
    <sld-editor [config]="config()" [underlay]="underlay()">
      <ng-template sldInspectorSection let-element>
        <div class="host-section" [attr.data-ref]="element.ref">{{ element.equipment?.id ?? 'none' }}</div>
      </ng-template>
    </sld-editor>
  `,
})
class EditorHost {
  config = signal<SldEditorConfigInput | undefined>(undefined);
  underlay = signal<Underlay | null>(null);
}

async function renderEditor(config?: SldEditorConfigInput, underlay: Underlay | null = null) {
  useEditorStore.getState().setDiagram(DIAGRAM);
  TestBed.configureTestingModule({ imports: [EditorHost], providers: [provideSldEditor({ persistence: { enabled: false } })] });
  const fixture = TestBed.createComponent(EditorHost);
  fixture.componentInstance.config.set(config);
  fixture.componentInstance.underlay.set(underlay);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, root: fixture.nativeElement as HTMLElement };
}

async function select(fixture: { detectChanges(): void; whenStable(): Promise<unknown> }, id: string) {
  useEditorStore.getState().setSelection([id]);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
}

describe('host extensions: editor', () => {
  it('renders the host inspector section for the selected element', async () => {
    const { fixture, root } = await renderEditor();
    await select(fixture, 'QF1');
    // Inside the original's floating RightPanel → PropertyPanel, where the
    // original shows the element's parameters (just before the params form).
    const panel = root.querySelector('sld-right-panel aside.ole-right-panel')!;
    expect(panel).not.toBeNull();
    const section = panel.querySelector('sld-prop-element [data-sld-host-section] .host-section')!;
    expect(section).not.toBeNull();
    const params = panel.querySelector('sld-prop-element sld-prop-params-section')!;
    expect(section.compareDocumentPosition(params) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(section.getAttribute('data-ref')).toBe('breaker:QF1');
    expect(section.textContent).toBe('B630');
    // the built-in symbol parameter form is still there by default
    expect(root.querySelector('sld-prop-element sld-prop-params-section')).not.toBeNull();
  });

  it('hides the symbol parameter form with features.symbolParams false', async () => {
    const { fixture, root } = await renderEditor({ features: { symbolParams: false } });
    await select(fixture, 'QF1');
    expect(root.querySelector('sld-right-panel sld-prop-element .host-section')).not.toBeNull();
    expect(root.querySelector('sld-right-panel sld-prop-element sld-prop-params-section')).toBeNull();
  });

  it('renders no host section without a single selected element', async () => {
    const { fixture, root } = await renderEditor();
    expect(root.querySelector('[data-sld-host-section]')).toBeNull();
    useEditorStore.getState().setSelection(['QF1', 'L1']);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(root.querySelector('[data-sld-host-section]')).toBeNull();
  });

  it('draws the underlay in world coordinates below the drawing', async () => {
    const { root } = await renderEditor(undefined, UNDERLAY);
    const img = root.querySelector('.ole-viewport > g.ole-underlay-layer image')!;
    expect(img).not.toBeNull();
    expect(img.getAttribute('x')).toBe('-10');
    expect(img.getAttribute('y')).toBe('-20');
    expect(img.getAttribute('width')).toBe('100');
    expect(img.getAttribute('height')).toBe('50');
    expect(img.getAttribute('opacity')).toBe('0.4');
    // first child of the viewport: below everything
    expect(root.querySelector('.ole-viewport')!.firstElementChild!.classList.contains('ole-underlay-layer')).toBe(true);
  });

  it('keeps ref and equipment through an edit in the inspector', async () => {
    await renderEditor();
    useEditorStore.getState().updateElement('QF1', { name: 'QF1-A' });
    expect(useEditorStore.getState().diagram.elements[0]).toMatchObject({ ref: 'breaker:QF1', equipment: { type: 'breaker', id: 'B630' } });
  });
});

@Component({
  imports: [SldViewerComponent],
  template: `<sld-viewer [diagram]="diagram" [underlay]="underlay" [highlightIds]="highlight()" (elementClick)="clicks.push($event)" (wireClick)="wires.push($event)" />`,
})
class ViewerHost {
  diagram = DIAGRAM;
  underlay = UNDERLAY;
  highlight = signal<string[]>([]);
  clicks: SldElementClick[] = [];
  wires: SldElementClick[] = [];
}

describe('host extensions: viewer', () => {
  async function renderViewer() {
    TestBed.configureTestingModule({ imports: [ViewerHost] });
    const fixture = TestBed.createComponent(ViewerHost);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    return { fixture, root: fixture.nativeElement as HTMLElement };
  }

  it('draws the underlay', async () => {
    const { root } = await renderViewer();
    expect(root.querySelector('.ole-underlay-layer image')!.getAttribute('href')).toBe(UNDERLAY.href);
  });

  it('marks highlighted elements and wires', async () => {
    const { fixture, root } = await renderViewer();
    fixture.componentInstance.highlight.set(['QF1', 'w1']);
    fixture.detectChanges();
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    expect(root.querySelector('[data-element-id="QF1"]')!.classList.contains('ole-highlight')).toBe(true);
    expect(root.querySelector('[data-element-id="L1"]')!.classList.contains('ole-highlight')).toBe(false);
    expect(root.querySelectorAll('.ole-wire.ole-highlight').length).toBeGreaterThan(0);
    fixture.componentInstance.highlight.set([]);
    fixture.detectChanges();
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    expect(root.querySelectorAll('.ole-highlight').length).toBe(0);
  });

  it('reports element and wire clicks separately', async () => {
    const { fixture, root } = await renderViewer();
    (root.querySelector('[data-element-id="QF1"] .ole-element-hit') as SVGElement).dispatchEvent(new MouseEvent('click', { bubbles: true }));
    (root.querySelector('.ole-wire-hit[data-wire-id="w1"]') as SVGElement).dispatchEvent(new MouseEvent('click', { bubbles: true }));
    fixture.detectChanges();
    expect(fixture.componentInstance.clicks.map((c) => c.id)).toEqual(['QF1']);
    expect(fixture.componentInstance.wires.map((c) => c.id)).toEqual(['w1']);
  });
});
