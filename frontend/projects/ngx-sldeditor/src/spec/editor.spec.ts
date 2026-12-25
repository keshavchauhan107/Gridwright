import { Component, signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { SldEditorComponent } from '../lib/ui/editor/sld-editor.component';
import { provideSldEditor, type SldEditorConfigInput } from '../lib/ui/config';
import { useEditorStore } from '../lib/core/store';
import type { DiagramFile } from '../lib/core/model';

const DIAGRAM: DiagramFile = {
  version: '1',
  meta: { title: 'Spec bus' },
  elements: [
    { id: 'QF1', kind: 'breaker' },
    { id: 'L1', kind: 'load' },
  ],
  wires: [{ id: 'w1', ends: ['QF1.t2', 'L1.t_top'] }],
};

@Component({
  imports: [SldEditorComponent],
  template: `<sld-editor [diagram]="diagram" [config]="config()" [readOnly]="readOnly()" />`,
})
class Host {
  diagram = DIAGRAM;
  config = signal<SldEditorConfigInput | undefined>(undefined);
  readOnly = signal(false);
}

async function render(config?: SldEditorConfigInput, readOnly = false) {
  useEditorStore.getState().setDiagram({ version: '1', elements: [] });
  TestBed.configureTestingModule({
    imports: [Host],
    providers: [provideSldEditor({ persistence: { enabled: false } })],
  });
  const fixture = TestBed.createComponent(Host);
  fixture.componentInstance.config.set(config);
  fixture.componentInstance.readOnly.set(readOnly);
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
  return { fixture, root: fixture.nativeElement as HTMLElement };
}

const q = (root: HTMLElement, sel: string) => root.querySelector(sel);
const btn = (root: HTMLElement, label: string) =>
  root.querySelector(`button[aria-label="${label}"]`) as HTMLButtonElement | null;

async function settle(fixture: { detectChanges(): void; whenStable(): Promise<unknown> }) {
  fixture.detectChanges();
  await fixture.whenStable();
  fixture.detectChanges();
}

describe('SldEditorComponent', () => {
  afterEach(() => useEditorStore.getState().setReadOnly(false));

  it('seeds the empty store with the diagram and renders the original floating chrome', async () => {
    const { root } = await render({ title: 'Single-line diagram' });
    expect(useEditorStore.getState().diagram.meta?.title).toBe('Spec bus');
    expect(q(root, '.ole-root')).not.toBeNull();
    // EditorShell's canvas wrapper + every floating piece.
    expect(q(root, '.ole-root > .relative.h-full.w-full.overflow-hidden')).not.toBeNull();
    expect(q(root, 'sld-top-bar [data-sld-brand]')?.textContent?.trim()).toBe('Single-line diagram');
    expect(q(root, 'sld-floating-toolbar [role=toolbar].ole-glass')).not.toBeNull();
    expect(q(root, 'sld-view-toolbar')).not.toBeNull();
    expect(q(root, 'sld-left-panel')).not.toBeNull();
    expect(q(root, 'sld-right-panel')).not.toBeNull();
    expect(q(root, 'sld-library-popover')).not.toBeNull();
    expect(q(root, '[data-sld-tool-hint]')).not.toBeNull();
    for (const label of ['Select', 'Pan', 'Busbar', 'Junction', 'Place', 'Wire', 'Draw', 'Undo', 'Redo', 'Layout']) {
      expect(btn(root, label), label).not.toBeNull();
    }
    expect(btn(root, 'File')).toBeNull(); // File is the menu trigger's text, not a label
    expect(root.querySelector('sld-file-menu')).not.toBeNull();
    expect(root.querySelector('sld-export-menu')).not.toBeNull();
    expect(root.querySelectorAll('.ole-element-layer > [data-element-id]').length).toBe(2);
  });

  it('hides the original part behind each feature flag', async () => {
    const { root } = await render({
      features: {
        header: false,
        toolRail: false,
        library: false,
        outline: false,
        inspector: false,
        statusBar: false,
        viewControls: false,
        contextualToolbar: false,
        onboarding: false,
        hoverLabel: false,
      },
    });
    for (const sel of [
      'sld-top-bar',
      'sld-floating-toolbar',
      'sld-left-panel',
      'sld-right-panel',
      'sld-library-popover',
      'sld-view-toolbar',
      'sld-contextual-toolbar',
      'sld-annotation-edit-toolbar',
      'sld-onboarding-card',
      'sld-element-hover-label',
    ]) {
      expect(q(root, sel), sel).toBeNull();
    }
    expect(q(root, 'sld-canvas')).not.toBeNull();
  });

  it('maps the finer flags onto the toolbar, top bar and view toolbar', async () => {
    const { root } = await render({
      features: {
        fileMenu: false,
        exportMenu: false,
        themeToggle: false,
        undoRedo: false,
        statusBar: false,
        annotations: false,
        health: false,
        grid: false,
      },
    });
    expect(q(root, 'sld-file-menu')).toBeNull();
    expect(q(root, 'sld-export-menu')).toBeNull();
    expect(btn(root, 'Switch to dark')).toBeNull();
    expect(btn(root, 'Undo')).toBeNull();
    expect(btn(root, 'Redo')).toBeNull();
    expect(btn(root, 'Draw')).toBeNull(); // no drawing tools left
    expect(q(root, '[data-sld-tool-hint]')).toBeNull();
    expect(q(root, 'sld-health-menu-btn')).toBeNull();
    expect(q(root, 'sld-vt-grid')).toBeNull();
    expect(btn(root, 'Wire')).not.toBeNull();
  });

  it('opens the library popover with the Place tool', async () => {
    const { root, fixture } = await render();
    expect(q(root, 'sld-library-popover [data-kind]')).toBeNull();
    useEditorStore.getState().setActiveTool('place');
    await settle(fixture);
    expect(q(root, 'sld-library-popover [data-kind]')).not.toBeNull();
    useEditorStore.getState().setActiveTool('select');
  });

  it('shows the right panel for a selection only', async () => {
    const { root, fixture } = await render();
    expect(q(root, 'sld-right-panel aside')).toBeNull();
    useEditorStore.getState().setSelection(['QF1']);
    await settle(fixture);
    expect(q(root, 'sld-right-panel aside')).not.toBeNull();
    useEditorStore.getState().setSelection([]);
    await settle(fixture);
    expect(q(root, 'sld-right-panel aside')).toBeNull();
  });

  it('falls back to Select when the active tool is not in the configured tool list', async () => {
    const { root } = await render({ tools: ['select', 'pan'] });
    expect(btn(root, 'Wire')).toBeNull();
    useEditorStore.getState().setActiveTool('wire');
    expect(useEditorStore.getState().activeTool).toBe('select');
    useEditorStore.getState().setActiveTool('pan');
    expect(useEditorStore.getState().activeTool).toBe('pan');
  });

  it('read-only mode drops the editing chrome and switches to the hand tool', async () => {
    const { root } = await render(undefined, true);
    expect(useEditorStore.getState().readOnly).toBe(true);
    expect(useEditorStore.getState().activeTool).toBe('pan');
    expect(q(root, 'sld-floating-toolbar')).toBeNull();
    expect(q(root, 'sld-right-panel')).toBeNull();
    expect(q(root, 'sld-view-toolbar')).not.toBeNull();
  });

  it('applies design-token overrides to the root', async () => {
    const { root, fixture } = await render({ tokens: { '--primary': 'rgb(1, 2, 3)' } });
    fixture.detectChanges();
    const el = root.querySelector('.ole-root') as HTMLElement;
    expect(el.style.getPropertyValue('--primary')).toBe('rgb(1, 2, 3)');
  });
});
