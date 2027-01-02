import { TestBed } from '@angular/core/testing';
import { beforeEach, describe, expect, it } from 'vitest';

import { ApiService } from '../../core/api.service';
import type { TreeNode } from '../../core/models';
import type { StudyView } from '../../core/study-state';
import { WorkspaceStore } from '../../core/workspace.store';
import { SELECTION_CAP, buildScreenContext, dropEmpty } from './screen-context';

function makeStore(): WorkspaceStore {
  TestBed.resetTestingModule();
  TestBed.configureTestingModule({ providers: [{ provide: ApiService, useValue: {} }] });
  return TestBed.inject(WorkspaceStore);
}

const feeder = (code: string, name: string): TreeNode => ({ level: 'feeder', code, name, children: [], has_map: true, has_sld: true });

describe('buildScreenContext', () => {
  beforeEach(() => globalThis.localStorage?.clear()); // absent in some test environments

  it('drops empty values but keeps false and 0', () => {
    const store = makeStore();
    const ctx = buildScreenContext(store);
    expect(ctx).toEqual({
      view: 'geo',
      panels: { chat: true, drawer: true, drawer_tab: 'hierarchy', search: false, properties: false, findings: 0, map_toolbar: true },
    });
    expect('active_feeder' in ctx).toBe(false);
    expect('selection' in ctx).toBe(false);
    expect('map' in ctx).toBe(false); // no map instance
    expect('sld' in ctx).toBe(false); // geo view
  });

  it('describes the active feeder, the selection, the overlay and the map camera', () => {
    const store = makeStore();
    store.tree.set([feeder('ASHB_11KV_008261', 'Ashbrook 8261')]);
    store.setActiveFeeder('ASHB_11KV_008261');
    store.selected.set({ type: 'breaker', id: 'BRK-1' });
    store.study.current.set({ overlay: { study_id: 'st_123', name: 'voltage' } } as StudyView);
    store.lastStudyId.set('st_123');
    store.mapViewport = () => ({ center: [77.2123456, 28.6123456], zoom: 14.23456, bbox: [77.1, 28.5, 77.3, 28.7] });
    const ctx = buildScreenContext(store);
    expect(ctx.active_feeder).toBe('ASHB_11KV_008261');
    expect(ctx.active_feeder_name).toBe('Ashbrook 8261');
    expect(ctx.selection).toEqual([{ type: 'breaker', id: 'BRK-1' }]);
    expect(ctx.selected).toEqual({ type: 'breaker', id: 'BRK-1' });
    expect(ctx.overlay).toEqual({ study_id: 'st_123', name: 'voltage' });
    expect(ctx.last_study_id).toBe('st_123');
    expect(ctx.map).toEqual({ center: [77.21235, 28.61235], zoom: 14.23, bbox: [77.1, 28.5, 77.3, 28.7] });
  });

  it('tells whether the camera is on, when there is one, and whether the list of what to say is open', () => {
    const store = makeStore();
    const camera = () => buildScreenContext(store).camera;
    expect('camera' in buildScreenContext(store)).toBe(false);
    store.camera.set('off');
    expect(camera()).toBe('off');
    store.camera.set('starting'); // the browser may be asking for permission: it is on its way
    expect(camera()).toBe('on');
    store.camera.set('on');
    expect(camera()).toBe('on');
    store.openPanel('help');
    expect(buildScreenContext(store).panels?.help).toBe(true);
  });

  it('caps the selection at 50 items without duplicates', () => {
    const store = makeStore();
    store.view.set('schematic');
    store.selected.set({ type: 'fuse', id: 'FU-0' });
    store.sldSelected.set(Array.from({ length: 80 }, (_, i) => ({ type: 'fuse', id: `FU-${i}` })));
    const ctx = buildScreenContext(store);
    expect(ctx.selection).toHaveLength(SELECTION_CAP);
    expect(new Set(ctx.selection!.map((s) => s.id)).size).toBe(SELECTION_CAP);
    expect(ctx.selection![0]).toEqual({ type: 'fuse', id: 'FU-0' });
    expect(ctx.map).toBeUndefined(); // the camera is the map's, not the diagram's
    expect(ctx.panels?.sld_strip).toBe(false);
  });

  it('tells in both views whether the toolbar is folded into its "Tools" tab', () => {
    const store = makeStore();
    for (const view of ['geo', 'schematic'] as const) {
      store.view.set(view);
      store.toolbarCollapsed.set(true);
      expect(buildScreenContext(store).panels?.map_toolbar).toBe(false);
      store.toolbarCollapsed.set(false);
      expect(buildScreenContext(store).panels?.map_toolbar).toBe(true);
    }
  });

  it('reports the schematic editor state', () => {
    const store = makeStore();
    store.view.set('schematic');
    store.sldStatus.set({ feeder: 'F1', state: 'pending', label: 'Saving soon' });
    store.sldHasSelection.set(true);
    expect(buildScreenContext(store).sld).toEqual({ open: true, has_selection: true, status: 'pending' });
  });

  it('keeps within the backend field limits: long names shortened, long ids left out', () => {
    const store = makeStore();
    const code = 'F'.repeat(100);
    store.tree.set([feeder(code, 'N'.repeat(300))]);
    store.setActiveFeeder(code);
    store.selected.set({ type: 'breaker', id: 'B'.repeat(200) });
    store.lastStudyId.set('s'.repeat(80));
    const ctx = buildScreenContext(store);
    expect(ctx.active_feeder).toBeUndefined(); // a shortened code would name another feeder
    expect(ctx.active_feeder_name).toHaveLength(120);
    expect(ctx.selected).toBeUndefined();
    expect(ctx.selection).toBeUndefined();
    expect(ctx.last_study_id).toBeUndefined();
  });
});

describe('dropEmpty', () => {
  it('removes null, undefined, empty strings, lists and objects recursively', () => {
    expect(dropEmpty({ a: null, b: undefined, c: '', d: [], e: {}, f: { g: null }, h: [null, '', {}], i: false, j: 0, k: 'x', l: [1] }))
      .toEqual({ i: false, j: 0, k: 'x', l: [1] });
    expect(dropEmpty({ n: Number.NaN })).toEqual({});
  });
});
