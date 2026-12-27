import { TestBed } from '@angular/core/testing';
import { Subject, of } from 'rxjs';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiService } from './api.service';
import type { FeatureCollection, UiAction } from './models';
import { MapCommand, WorkspaceStore } from './workspace.store';

function setup(api: unknown = {}): { store: WorkspaceStore; commands: MapCommand[]; focus: string[] } {
  globalThis.localStorage?.clear(); // absent in some test environments (Node 26 without a storage file)
  TestBed.resetTestingModule();
  TestBed.configureTestingModule({ providers: [{ provide: ApiService, useValue: api }] });
  const store = TestBed.inject(WorkspaceStore);
  const commands: MapCommand[] = [];
  const focus: string[] = [];
  store.mapCommands.subscribe((c) => commands.push(c));
  store.sldFocus.subscribe((c) => focus.push(c));
  return { store, commands, focus };
}

const geojson = (bbox: [number, number, number, number] | null, features: FeatureCollection['features'] = []): FeatureCollection =>
  ({ type: 'FeatureCollection', features, bbox, properties: { view: 'geo' } });

describe('WorkspaceStore.applyActions: voice and view actions (docs/voice-control.md §6.1)', () => {
  let store: WorkspaceStore;
  let commands: MapCommand[];
  let focus: string[];
  beforeEach(() => ({ store, commands, focus } = setup()));

  it('set_view switches the view without reloading the data', async () => {
    const version = store.sldVersion();
    await store.applyActions([{ type: 'set_view', view: 'schematic' }]);
    expect(store.view()).toBe('schematic');
    await store.applyActions([{ type: 'set_view', view: 'geo' }]);
    expect(store.view()).toBe('geo');
    expect(store.sldVersion()).toBe(version); // view-only actions do not redraw the diagram
  });

  it('an agent action still refreshes the data', async () => {
    const version = store.sldVersion();
    await store.applyActions([{ type: 'clear_overlay' }]);
    expect(store.sldVersion()).toBe(version + 1);
  });

  it('zoom steps, levels and fit go through the map command channel', async () => {
    await store.applyActions([{ type: 'zoom', zoom: 'in' }, { type: 'zoom', zoom: 'out' }, { type: 'zoom', zoom: 15 }]);
    expect(commands).toEqual([{ kind: 'zoom', step: 1 }, { kind: 'zoom', step: -1 }, { kind: 'zoom', level: 15 }]);
    // a level as text (director mode, older agents) still works; nonsense does nothing
    await store.applyActions([{ type: 'zoom', zoom: '12' as never }, { type: 'zoom', zoom: 'sideways' as never }]);
    expect(commands.slice(3)).toEqual([{ kind: 'zoom', level: 12 }]);
  });

  it('zoom fit frames the selected device, else the active feeder', async () => {
    store.activeFeeder.set('F1');
    store.activeGeojson.set(geojson([1, 2, 3, 4], [
      { type: 'Feature', id: 'd1', geometry: { type: 'Point', coordinates: [5, 6] }, properties: { layer: 'device', type: 'fuse', id: 'FU-1' } },
    ]));
    await store.applyActions([{ type: 'zoom', zoom: 'fit' }]);
    expect(commands.pop()).toEqual({ kind: 'fit', bbox: [1, 2, 3, 4] });
    store.selected.set({ type: 'fuse', id: 'FU-1' });
    await store.applyActions([{ type: 'zoom', zoom: 'fit' }]);
    expect(commands.pop()).toEqual({ kind: 'fit', bbox: [5, 6, 5, 6] });
  });

  it('zoom fit in the Schematic view fits the open diagram', async () => {
    store.view.set('schematic');
    store.activeFeeder.set('F1');
    await store.applyActions([{ type: 'zoom', zoom: 'fit' }]);
    expect(focus).toEqual(['F1']);
  });

  it('open_panel and close_panel map onto the panel signals', async () => {
    store.chatCollapsed.set(true);
    store.drawerCollapsed.set(true);
    const open = (panel: UiAction['panel']) => store.applyActions([{ type: 'open_panel', panel }]);
    const close = (panel: UiAction['panel']) => store.applyActions([{ type: 'close_panel', panel }]);

    await open('chat');
    expect(store.chatCollapsed()).toBe(false);
    await close('chat');
    expect(store.chatCollapsed()).toBe(true);

    await open('drawer');
    expect(store.drawerCollapsed()).toBe(false);
    await close('drawer');
    expect(store.drawerCollapsed()).toBe(true);

    store.drawerTab.set('properties');
    await open('layers'); // the Network tab of the drawer
    expect(store.drawerCollapsed()).toBe(false);
    expect(store.drawerTab()).toBe('hierarchy');
    await close('hierarchy');
    expect(store.drawerCollapsed()).toBe(true);

    await open('search');
    expect(store.searchOpen()).toBe(true);
    await close('search');
    expect(store.searchOpen()).toBe(false);

    await close('map_toolbar');
    expect(store.toolbarCollapsed()).toBe(true);
    await close('map_toolbar'); // it stays folded
    expect(store.toolbarCollapsed()).toBe(true);
    await open('map_toolbar');
    expect(store.toolbarCollapsed()).toBe(false);
    await open('map_toolbar');
    expect(store.toolbarCollapsed()).toBe(false);

    store.selected.set({ type: 'breaker', id: 'B1' });
    await open('properties');
    expect(store.drawerTab()).toBe('properties');
    expect(store.drawerCollapsed()).toBe(false);
    await close('properties');
    expect(store.drawerTab()).toBe('hierarchy');
    expect(store.drawerCollapsed()).toBe(true);
  });

  it('opens the findings panel unfolded and closes it like its close button', async () => {
    store.findings.set([{ rule_id: 'R1', severity: 'error', title: 't', message: 'm', feeder_code: 'F1', element_ids: [] }]);
    store.findingsMinimised.set(true);
    await store.applyActions([{ type: 'open_panel', panel: 'findings' }]);
    expect(store.findingsMinimised()).toBe(false);
    await store.applyActions([{ type: 'close_panel', panel: 'findings' }]);
    expect(store.findings()).toEqual([]);
  });

  it('close_panel all closes everything but the assistant', async () => {
    store.searchOpen.set(true);
    store.sldStripOpen.set(true);
    await store.applyActions([{ type: 'close_panel', panel: 'all' }]);
    expect(store.drawerCollapsed()).toBe(true);
    expect(store.searchOpen()).toBe(false);
    expect(store.sldStripOpen()).toBe(false);
    expect(store.toolbarCollapsed()).toBe(true);
    expect(store.chatCollapsed()).toBe(false);
  });

  it('clear_selection empties the map and diagram selection and leaves the properties tab', async () => {
    store.selected.set({ type: 'breaker', id: 'B1' });
    store.sldSelected.set([{ type: 'breaker', id: 'B1' }]);
    store.drawerTab.set('properties');
    await store.applyActions([{ type: 'clear_selection' }]);
    expect(store.selected()).toBeNull();
    expect(store.sldSelected()).toEqual([]);
    expect(store.drawerTab()).toBe('hierarchy');
    expect(commands).toContainEqual({ kind: 'clear_selection' });
  });

  it('clear_route removes the drawn route', async () => {
    await store.applyActions([{ type: 'show_route', coordinates: [[1, 2], [3, 4]] }]);
    expect(store.route()).toEqual([[1, 2], [3, 4]]);
    await store.applyActions([{ type: 'clear_route' }]);
    expect(store.route()).toBeNull();
  });

  it('fly_to keeps its numeric zoom', async () => {
    await store.applyActions([{ type: 'fly_to', lonlat: [77, 28], zoom: 17 }]);
    expect(commands).toEqual([{ kind: 'fly', lonlat: [77, 28], zoom: 17 }]);
  });
});

describe('WorkspaceStore.applyActions: the voice agent element actions (docs/voice-agent.md §12)', () => {
  let store: WorkspaceStore;
  let commands: MapCommand[];
  beforeEach(() => ({ store, commands } = setup()));

  it('select_elements: one device becomes the selected device; every ref is highlighted and framed', async () => {
    const version = store.sldVersion();
    await store.applyActions([{ type: 'select_elements', ids: ['transformer:TR-7'] }]);
    expect(store.selected()).toEqual({ type: 'transformer', id: 'TR-7' });
    expect(commands).toEqual([{ kind: 'highlight', ids: ['transformer:TR-7'], severity: 'info' }]);
    await store.applyActions([{ type: 'select_elements', ids: ['fuse:F1', 'fuse:F2'] }]);
    expect(store.selected()).toEqual({ type: 'transformer', id: 'TR-7' }); // several: the device selection stays
    expect(commands.pop()).toEqual({ kind: 'highlight', ids: ['fuse:F1', 'fuse:F2'], severity: 'info' });
    expect(store.sldVersion()).toBe(version); // view only: no reload
  });

  it('zoom_to_element frames the element and makes it "it", without opening its properties', async () => {
    store.sldSelected.set([{ type: 'fuse', id: 'F9' }]);
    await store.applyActions([{ type: 'zoom_to_element', id: 'transformer:TR-7' }]);
    expect(commands.pop()).toEqual({ kind: 'highlight', ids: ['transformer:TR-7'], severity: 'info', quiet: true });
    expect(store.selected()).toEqual({ type: 'transformer', id: 'TR-7' });
    expect(store.selectedQuietly).toBe(store.selected()); // app.ts leaves the drawer closed for it
    expect(store.sldSelected()).toEqual([]);
    await store.applyActions([{ type: 'zoom_to_element', id: 'node:N4' }]); // no device: nothing stays selected
    expect(commands.pop()).toEqual({ kind: 'highlight', ids: ['node:N4'], severity: 'info', quiet: true });
    expect(store.selected()).toBeNull();
  });

  it('elements named while the diagram editor is still loading wait for it', async () => {
    store.view.set('schematic');
    await store.applyActions([{ type: 'zoom_to_element', id: 'fuse:F1' }]);
    expect(store.outlineWaiting).toEqual({ ids: ['fuse:F1'], quiet: true });
    store.sldStatus.set({ feeder: 'F1', state: 'saved', label: '' }); // the editor is there
    await store.applyActions([{ type: 'select_elements', ids: ['fuse:F2'] }]);
    expect(store.outlineWaiting).toBeNull();
  });

  it('open_properties selects the device and opens its properties; a node has none', async () => {
    await store.applyActions([{ type: 'open_properties', id: 'breaker:BRK-1' }]);
    expect(store.selected()).toEqual({ type: 'breaker', id: 'BRK-1' });
    expect(store.drawerTab()).toBe('properties');
    await store.applyActions([{ type: 'open_properties', id: 'node:N4' }]);
    expect(store.selected()).toEqual({ type: 'breaker', id: 'BRK-1' });
    expect(store.toast()?.text).toBe('Only devices have a properties panel');
  });
});

describe('WorkspaceStore.applyActions: an edit made by voice (network_changed, docs/voice-agent.md §12)', () => {
  let answers: Subject<FeatureCollection>[];
  const api = { geojson: vi.fn() };
  let store: WorkspaceStore;
  let commands: MapCommand[];
  const changed = (feeder: string, ...ids: string[]): UiAction => ({ type: 'network_changed', feeder, ids });
  const outlined = () => commands.filter((c) => c.kind !== 'fit');
  const answer = async (request: number) => {
    answers[request].next(geojson([1, 2, 3, 4]));
    answers[request].complete();
    for (let i = 0; i < 6; i++) await Promise.resolve();
  };

  beforeEach(() => {
    answers = [];
    api.geojson.mockReset().mockImplementation(() => {
      answers.push(new Subject());
      return answers[answers.length - 1];
    });
    ({ store, commands } = setup(api));
    store.activeFeeder.set('F1');
  });

  it('loads the feeder again where it is shown, then selects what was drawn without opening the drawer', async () => {
    const [network, diagram] = [store.networkVersion(), store.sldVersion()];
    const done = store.applyActions([changed('F1', 'transformer:T1')]);
    expect(api.geojson).toHaveBeenCalledWith('F1', 'geo');
    expect(outlined()).toEqual([]); // not before the map draws it
    await answer(0);
    await done;
    expect(store.networkVersion()).toBe(network + 1); // the properties panel reloads
    expect(store.selected()).toEqual({ type: 'transformer', id: 'T1' });
    expect(store.selectedQuietly).toBe(store.selected());
    expect(commands).toEqual([{ kind: 'highlight', ids: ['transformer:T1'], severity: 'info', quiet: true }]); // no fit
    expect(store.sldVersion()).toBe(diagram); // the Schematic view loads its diagram when it opens
  });

  it('several elements are outlined together; an undo that drew nothing clears the selection', async () => {
    api.geojson.mockImplementation(() => of(geojson([1, 2, 3, 4])));
    store.selected.set({ type: 'fuse', id: 'F9' });
    await store.applyActions([changed('F1', 'section:S1', 'section:S2')]);
    expect(store.selected()).toBeNull();
    expect(commands.pop()).toEqual({ kind: 'highlight', ids: ['section:S1', 'section:S2'], severity: 'info', quiet: true });
    store.selected.set({ type: 'fuse', id: 'F9' });
    await store.applyActions([changed('F1')]);
    expect(store.selected()).toBeNull();
    expect(commands.pop()).toEqual({ kind: 'clear_selection' });
  });

  it('in the Schematic view the diagram is loaded again', async () => {
    store.view.set('schematic');
    const diagram = store.sldVersion();
    await store.applyActions([changed('F1', 'node:N4')]);
    expect(store.sldVersion()).toBe(diagram + 1);
    expect(api.geojson).not.toHaveBeenCalled();
    expect(commands).toEqual([{ kind: 'highlight', ids: ['node:N4'], severity: 'info', quiet: true }]);
  });

  it('a feeder that is not on screen is only marked as changed', async () => {
    store.selected.set({ type: 'fuse', id: 'F9' });
    await store.applyActions([changed('F2', 'transformer:T1')]);
    expect(api.geojson).not.toHaveBeenCalled();
    expect(store.selected()).toEqual({ type: 'fuse', id: 'F9' });
    expect(commands).toEqual([]);
  });

  it('of two edits in a row the later one stays selected, whichever is loaded first', async () => {
    const first = store.applyActions([{ type: 'focus_feeder', feeder: 'F2' }, changed('F2', 'fuse:A')]);
    const second = store.applyActions([changed('F2', 'fuse:B')]);
    await answer(1);
    expect(store.selected()).toEqual({ type: 'fuse', id: 'B' });
    await answer(0); // only now does the first list get to its edit
    await Promise.all([first, second]);
    expect(store.selected()).toEqual({ type: 'fuse', id: 'B' });
    expect(api.geojson).toHaveBeenCalledTimes(2);
  });
});
