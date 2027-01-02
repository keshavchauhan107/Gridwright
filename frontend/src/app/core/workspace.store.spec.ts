import { TestBed } from '@angular/core/testing';
import { Observable, Subject, of } from 'rxjs';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiService } from './api.service';
import { ChatService } from './chat.service';
import type { FeatureCollection, Meta, StudyOverlay, UiAction } from './models';
import { CAMERA_WAIT_MS, MapCommand, WorkspaceStore } from './workspace.store';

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

describe('WorkspaceStore findings ownership', () => {
  const finding = { rule_id: 'R1', severity: 'warning' as const, title: 't', message: 'm', feeder_code: 'A', element_ids: [] };
  const report = { findings: [finding], counts: { error: 0, warning: 1 } };
  const geo = () => of(geojson([0, 0, 1, 1]));

  it('discards late validation after A → B → A, including its notification', async () => {
    const pending = new Subject<typeof report>();
    const { store } = setup({ validate: () => pending, geojson: geo });
    await store.focusFeeder('A', 'geo');
    const validation = store.validateActive();
    await store.focusFeeder('B', 'geo');
    await store.focusFeeder('A', 'geo');
    pending.next(report);
    await validation;
    expect(store.findings()).toEqual([]);
    expect(store.toast()).toBeNull();
  });

  it('clears existing findings on a schematic switch and rejects mismatched agent findings', async () => {
    const { store } = setup({ validate: () => of(report), geojson: geo });
    await store.focusFeeder('A', 'geo');
    await store.validateActive();
    expect(store.findings()).toEqual([finding]);
    await store.focusFeeder('B', 'schematic');
    expect(store.findings()).toEqual([]);
    await store.applyActions([{ type: 'show_findings', feeder: 'A', findings: [finding] }]);
    expect(store.findings()).toEqual([]);
  });

  it('keeps the newest validation and invalidates it on edit', async () => {
    const first = new Subject<typeof report>();
    const { store } = setup({ validate: vi.fn().mockReturnValueOnce(first).mockReturnValue(of(report)), geojson: geo });
    await store.focusFeeder('A', 'geo');
    const old = store.validateActive();
    await store.validateActive();
    first.next({ ...report, findings: [] });
    await old;
    expect(store.findings()).toEqual([finding]);
    store.networkChanged('A');
    expect(store.findings()).toEqual([]);
  });

  it('rejects validation pending during undo', async () => {
    const pending = new Subject<typeof report>();
    const { store } = setup({ validate: () => pending, undo: () => of({}), geojson: geo });
    await store.focusFeeder('A', 'geo');
    const validation = store.validateActive();
    await store.undo();
    pending.next(report);
    await validation;
    expect(store.findings()).toEqual([]);
    expect(store.toast()?.text).toBe('Undone');
  });

  it('does not revive findings on a late failure or after an edit during validation', async () => {
    const edit = new Subject<typeof report>();
    const failure = new Subject<typeof report>();
    const { store } = setup({ validate: vi.fn().mockReturnValueOnce(edit).mockReturnValue(failure), geojson: geo });
    await store.focusFeeder('A', 'geo');
    const validation = store.validateActive();
    store.networkChanged('A');
    edit.next(report);
    await validation;
    expect(store.findings()).toEqual([]);
    const retry = store.validateActive();
    store.setActiveFeeder('B');
    failure.error(new Error('offline'));
    await retry;
    expect(store.toast()).toBeNull();
  });

  it('keeps newer validation when closing an older overlay, then clears it on deselection', async () => {
    const { store } = setup({
      study: () => of({ feeder: 'A', network_state: 'current', violations: [finding] }),
      studyOverlay: () => of({ study_id: 'st', name: 'voltage', feeder: 'A' }),
      validate: () => of(report), geojson: geo,
    });
    await store.showStudyOverlay('st', 'voltage', null);
    expect(store.findingsSource()).toBe('Study');
    await store.validateActive();
    store.clearStudyOverlay();
    expect(store.findingsSource()).toBe('Validation');
    expect(store.findings()).toEqual([finding]);
    store.setSelected('geo', ['A'], false);
    expect(store.findings()).toEqual([]);
    expect(store.toast()).toBeNull();
  });

  it('ignores a late study overlay after switching feeders in 3D', async () => {
    const overlay = new Subject<StudyOverlay>();
    const { store } = setup({ study: () => of({ feeder: 'A', network_state: 'current', violations: [finding] }), studyOverlay: () => overlay, geojson: geo });
    store.meta.set({ scenes: true } as Meta);
    await store.applyActions([{ type: 'focus_feeder', feeder: 'A', view: '3d' }]);
    const loading = store.showStudyOverlay('st', 'voltage', null);
    await Promise.resolve();
    await store.focusFeeder('B', 'geo');
    overlay.next({ study_id: 'st', name: 'voltage', feeder: 'A' } as StudyOverlay);
    await loading;
    expect(store.studyOverlay()).toBeNull();
    expect(store.findings()).toEqual([]);
  });
});

/** A Study service with results of several runs; `state` says what the backend answers about the network of each. */
function studies(state: Record<string, string>, more: Record<string, Record<string, unknown>> = {}) {
  const result = (id: string) => ({
    study_id: id, feeder: 'A', status: 'done', study_types: ['powerflow'], network_state: state[id], created: '2027-01-02T08:00:00+00:00',
    overlays: { voltage: '/v', loading: '/l' }, primary_overlay: 'voltage', overlay_levels: [1],
    violations: [{ rule_id: id, severity: 'warning', title: 't', message: 'm', feeder_code: 'A', element_ids: [] }], ...more[id],
  });
  return {
    study: vi.fn((id: string) => of(result(id))),
    studyOverlay: (id: string, name: string) => of({ study_id: id, name, feeder: 'A' } as StudyOverlay),
    geojson: () => of(geojson([0, 0, 1, 1])),
    validate: () => of({ findings: [], counts: { error: 0, warning: 0 } }),
    commands: () => of({}),
    result,
  };
}

describe('WorkspaceStore: results of an earlier network (docs/audit-and-fix-plan.md D2)', () => {
  const rules = (store: WorkspaceStore) => store.findings().map((f) => f.rule_id);

  it('an old result opened after an edit does not take the place of the current one', async () => {
    const { store } = setup(studies({ st_old: 'changed', st_new: 'current' }));
    await store.focusFeeder('A', 'geo');
    await store.applyCommands([{}], 'edit');
    await store.showStudyOverlay('st_new', 'voltage', null);
    expect(rules(store)).toEqual(['st_new']);

    await store.showStudyOverlay('st_old', 'loading', null);
    expect(store.studyOverlay()).toMatchObject({ study_id: 'st_old', name: 'loading' }); // on the map, as an earlier result
    expect(store.study.earlier()?.run).toMatchObject({ study_id: 'st_old', network_state: 'changed' });
    expect(store.study.current()?.run.study_id).toBe('st_new');
    expect(rules(store)).toEqual(['st_new']);
    expect(store.lastStudyId()).toBe('st_new');

    store.closeStudy();
    expect(store.studyOverlay()).toMatchObject({ study_id: 'st_new', name: 'voltage' });
    store.closeStudy();
    expect(store.studyOverlay()).toBeNull();
    expect(rules(store)).toEqual([]);
  });

  it('the current result becomes an earlier one when the network was edited in another window', async () => {
    const state: Record<string, string> = { st_old: 'changed', st_new: 'current' };
    const { store } = setup(studies(state));
    await store.showStudyOverlay('st_new', 'voltage', null);
    await store.showStudyOverlay('st_old', 'voltage', null);
    state['st_new'] = 'changed';
    store.closeStudy();
    await vi.waitFor(() => expect(store.study.earlier()?.run.study_id).toBe('st_new'));
    expect(store.study.current()).toBeNull();
    expect(rules(store)).toEqual([]);

    state['st_new'] = 'current'; // and opened again from the chat
    await store.showStudyOverlay('st_new', 'voltage', null);
    expect(rules(store)).toEqual(['st_new']);
    state['st_new'] = 'changed';
    await store.showStudyOverlay('st_new', 'voltage', null);
    expect(store.study.current()).toBeNull();
    expect(rules(store)).toEqual([]);
  });

  it('a result that cannot be compared is an earlier one too', async () => {
    const { store } = setup(studies({}));
    await store.showStudyOverlay('st_1', null, null);
    expect(store.study.current()).toBeNull();
    expect(store.study.earlier()?.run.network_state).toBe('unknown');
    expect(rules(store)).toEqual([]);
  });

  it('opening an old result leaves a validation on its way alone', async () => {
    const pending = new Subject<unknown>();
    const { store } = setup({ ...studies({ st_old: 'changed' }), validate: () => pending });
    await store.focusFeeder('A', 'geo');
    const validation = store.validateActive();
    await store.showStudyOverlay('st_old', null, null);
    const finding = { rule_id: 'V', severity: 'error', title: 't', message: 'm', feeder_code: 'A', element_ids: [] };
    pending.next({ findings: [finding], counts: { error: 1, warning: 0 } });
    await validation;
    expect(rules(store)).toEqual(['V']);
    expect(store.findingsSource()).toBe('Validation');
  });

  it('the findings asked for last stay, whichever answer comes first', async () => {
    const overlay = new Subject<StudyOverlay>();
    const { store } = setup({ ...studies({ st: 'current' }), studyOverlay: () => overlay });
    await store.focusFeeder('A', 'geo');
    const study = store.showStudyOverlay('st', 'voltage', null);
    await store.validateActive(); // asked later, answered first
    overlay.next({ study_id: 'st', name: 'voltage', feeder: 'A' } as StudyOverlay);
    await study;
    expect(store.studyOverlay()?.study_id).toBe('st');
    expect(store.findingsSource()).toBe('Validation');
    expect(rules(store)).toEqual([]);
  });

  it('runs an old study again and shows the new result in its place, with the overlay that was open', async () => {
    const api = { ...studies({ st_old: 'changed', st_2: 'current' }), rerunStudy: vi.fn() };
    api.rerunStudy.mockReturnValue(of(api.result('st_2')));
    const { store } = setup(api);
    await store.showStudyOverlay('st_old', 'loading', null);
    await store.rerunStudy('st_old');
    expect(api.rerunStudy).toHaveBeenCalledExactlyOnceWith('st_old');
    expect(store.study.earlier()).toBeNull();
    expect(store.studyOverlay()).toMatchObject({ study_id: 'st_2', name: 'loading' });
    expect(rules(store)).toEqual(['st_2']);
    expect(store.study.rerunning()).toBeNull();
  });

  it('waits for a study that takes long, and shows nothing when another feeder was opened meanwhile', async () => {
    vi.useFakeTimers();
    try {
      const api = { ...studies({ st_old: 'changed', st_2: 'current' }), rerunStudy: () => of({ study_id: 'st_2', status: 'queued' }) };
      const { store } = setup(api);
      await store.showStudyOverlay('st_old', null, null);
      api.study.mockReturnValueOnce(of({ study_id: 'st_2', status: 'running' } as any));
      const again = store.rerunStudy('st_old');
      expect(store.study.rerunning()).toBe('st_old');
      await vi.advanceTimersByTimeAsync(2_000);
      expect(store.study.rerunning()).toBe('st_old');
      await store.focusFeeder('B', 'geo');
      await vi.advanceTimersByTimeAsync(2_000);
      await again;
      expect(store.activeFeeder()).toBe('B');
      expect(store.studyOverlay()).toBeNull();
      expect(store.toast()?.text).toContain('The study of A has finished');
    } finally {
      vi.useRealTimers();
    }
  });

  it('says why a study cannot be run again and keeps what is shown', async () => {
    const { store } = setup({ ...studies({ st_old: 'changed' }), rerunStudy: () => of({ study_id: 'st_2', status: 'failed', error: "No node 'N9'" }) });
    await store.showStudyOverlay('st_old', null, null);
    await store.rerunStudy('st_old');
    expect(store.toast()).toMatchObject({ tone: 'error', text: expect.stringContaining("No node 'N9'") });
    expect(store.studyOverlay()?.study_id).toBe('st_old');
  });

  it('another overlay or level of the study on the map asks for that overlay only', async () => {
    const api = { ...studies({ st_old: 'changed', st_new: 'current' }, { st_old: { overlay_levels_by_name: { loading: [0.5], voltage: [1, 0.5] } } }),
      studyOverlay: vi.fn((id: string, name: string, level: number | null) => of({ study_id: id, name, feeder: 'A', level } as StudyOverlay)) };
    const { store } = setup(api);
    await store.showStudyOverlay('st_new', null, null);
    await store.showStudyOverlay('st_old', 'voltage', 1);
    await store.switchStudyOverlay('loading', 1); // there is none at this level: its own
    expect(api.studyOverlay).toHaveBeenLastCalledWith('st_old', 'loading', null);
    await store.switchStudyOverlay('voltage', 0.5);
    expect(api.studyOverlay).toHaveBeenLastCalledWith('st_old', 'voltage', 0.5);
    expect(api.study).toHaveBeenCalledTimes(2);
    expect(store.study.earlier()?.overlay).toMatchObject({ study_id: 'st_old', name: 'voltage', level: 0.5 });
    expect(store.study.current()?.overlay).toMatchObject({ study_id: 'st_new', name: 'voltage' });
  });

  it('a study of a whole substation is shown on the feeder that is open, though it is named after the substation', async () => {
    const api = studies({ st: 'current' }, { st: { feeder: 'SUB', feeders: ['A', 'B'] } });
    const { store } = setup({ ...api, studyOverlay: () => of({ study_id: 'st', name: 'voltage', feeder: 'SUB' } as StudyOverlay) });
    await store.focusFeeder('B', 'geo');
    await store.showStudyOverlay('st', null, null);
    expect(store.activeFeeder()).toBe('B');
    expect(store.studyOverlay()).toMatchObject({ study_id: 'st', feeder: 'B' });
    await store.focusFeeder('C', 'geo');
    await store.showStudyOverlay('st', null, null);
    expect(store.activeFeeder()).toBe('A');
  });
});

describe('WorkspaceStore.applyActions: voice and view actions (docs/voice-control.md §6.1)', () => {
  let store: WorkspaceStore;
  let commands: MapCommand[];
  let focus: string[];
  beforeEach(() => ({ store, commands, focus } = setup()));

  it('restores the exact panel arrangement after using a drawer in focus mode', () => {
    store.toggleChat();
    store.toggleFocusMode();
    expect([store.drawerCollapsed(), store.chatCollapsed()]).toEqual([true, true]);
    store.toggleChat();
    store.toggleFocusMode();
    expect([store.drawerCollapsed(), store.chatCollapsed()]).toEqual([false, true]);
    expect(store.focusMode()).toBe(false);
    expect(globalThis.localStorage?.getItem('gridplan.chatCollapsed')).toBe('1');
  });

  it('keeps a single overlay across phone and tablet sizes and restores desktop preferences', () => {
    store.toggleChat();
    store.layoutPanels(390);
    expect(store.panelOpen()).toBe(false);
    store.openDrawer('hierarchy');
    store.toggleChat();
    store.layoutPanels(768);
    expect([store.drawerCollapsed(), store.chatCollapsed()]).toEqual([true, false]);
    expect(globalThis.localStorage?.getItem('gridplan.chatCollapsed')).toBe('1');
    store.openDrawer('properties');
    expect([store.drawerCollapsed(), store.chatCollapsed()]).toEqual([false, true]);
    store.showCanvas();
    expect(store.panelOpen()).toBe(false);
    store.layoutPanels(1260);
    expect([store.drawerCollapsed(), store.chatCollapsed()]).toEqual([false, true]);
  });

  it('preserves desktop focus across a temporary compact layout', () => {
    store.toggleFocusMode();
    store.layoutPanels(1024);
    store.toggleChat();
    store.layoutPanels(1440);
    expect([store.drawerCollapsed(), store.chatCollapsed()]).toEqual([true, true]);
    store.toggleFocusMode();
    expect([store.drawerCollapsed(), store.chatCollapsed()]).toEqual([false, false]);
  });

  it('set_view switches the view without reloading the data', async () => {
    const version = store.sldVersion();
    await store.applyActions([{ type: 'set_view', view: 'schematic' }]);
    expect(store.view()).toBe('schematic');
    await store.applyActions([{ type: 'set_view', view: 'geo' }]);
    expect(store.view()).toBe('geo');
    expect(store.sldVersion()).toBe(version); // view-only actions do not redraw the diagram
  });

  it('set_view opens the 3D view where there is one', async () => {
    await store.applyActions([{ type: 'set_view', view: '3d' }]);
    expect(store.threeD()).toBe(false);
    expect(store.toast()?.text).toContain('not available');
    store.meta.set({ scenes: true } as Meta);
    await store.applyActions([{ type: 'set_view', view: '3d' }]);
    expect([store.view(), store.threeD()]).toEqual(['geo', true]);
  });

  it('focus_feeder opens a feeder in 3D or, asked for the map by name, back on the map', async () => {
    ({ store, commands } = setup({ geojson: () => of(geojson([0, 0, 1, 1])) }));
    store.meta.set({ scenes: true } as Meta);
    await store.applyActions([{ type: 'focus_feeder', feeder: 'F1', view: '3d' }]);
    expect([store.activeFeeder(), store.view(), store.threeD()]).toEqual(['F1', 'geo', true]);
    expect(commands).toEqual([]); // the 3D view opens in the feeder's street
    await store.applyActions([{ type: 'focus_feeder', feeder: 'F2', view: '3d' }]);
    expect(commands.map((c) => c.kind)).toEqual(['fit']); // it is there already: go to the other feeder
    await store.applyActions([{ type: 'focus_feeder', feeder: 'F1' }]);
    expect(store.threeD()).toBe(true);
    await store.applyActions([{ type: 'focus_feeder', feeder: 'F1', view: 'geo' }]);
    expect(store.threeD()).toBe(false);
  });

  it('show_overlay shows a study in 3D when it is asked to, and stays there for the next one', async () => {
    const overlay = { study_id: 'st_1', name: 'voltage', feeder: 'F1' } as StudyOverlay;
    ({ store, commands } = setup({
      study: () => of({ feeder: 'F1', network_state: 'current', overlays: { voltage: '/v' }, violations: [] }),
      studyOverlay: (_: string, name: string) => of({ ...overlay, name }),
      geojson: () => of(geojson([0, 0, 1, 1])),
    }));
    store.meta.set({ scenes: true } as Meta);
    await store.applyActions([{ type: 'show_overlay', study_id: 'st_1', feeder: 'F1', view: '3d', lonlat: [1, 2] }]);
    expect(store.threeD()).toBe(true);
    expect(store.studyOverlay()?.name).toBe('voltage');
    expect(commands).toEqual([{ kind: 'fly', lonlat: [1, 2], zoom: 16 }]);
    await store.applyActions([{ type: 'show_overlay', study_id: 'st_1', feeder: 'F1', overlay: 'loading' }]);
    expect([store.threeD(), store.studyOverlay()?.name]).toEqual([true, 'loading']);
  });

  it('show_clearances opens the check in the 3D view, if there is one', async () => {
    ({ store, commands } = setup({ geojson: () => of(geojson([0, 0, 1, 1])) }));
    await store.applyActions([{ type: 'show_clearances', feeder: 'F1' }]);
    expect(commands).toEqual([]);
    store.meta.set({ scenes: true } as Meta);
    await store.applyActions([{ type: 'show_clearances', feeder: 'F1' }]);
    expect(store.threeD()).toBe(true);
    expect(commands).toEqual([{ kind: 'clearances' }]);
  });

  it('the camera goes on and off like a panel', async () => {
    await store.applyActions([{ type: 'open_panel', panel: 'camera' }]);
    expect(store.camera()).toBeNull(); // none to be had here
    expect(store.toast()?.text).toBe('There is no camera to use here');
    store.camera.set('off');
    await store.applyActions([{ type: 'open_panel', panel: 'camera' }]);
    expect(store.camera()).toBe('starting');
    store.camera.set('on');
    await store.applyActions([{ type: 'open_panel', panel: 'camera' }]);
    expect(store.camera()).toBe('on');
    await store.applyActions([{ type: 'close_panel', panel: 'all' }]);
    expect(store.camera()).toBe('off');
  });

  it('a sketch is read once the camera is on, and only then', async () => {
    const version = store.sldVersion();
    const read = vi.fn(async () => undefined);
    const lens = { picture: async () => null, sent: () => undefined, read };
    const sketch: UiAction = { type: 'read_sketch', name: 'Lake Road', substation: 'RVSD', voltage_kv: 11 };
    store.camera.set('off');
    await store.applyActions([sketch]);
    expect(store.toast()?.text).toContain('The camera is off');
    vi.useFakeTimers();
    try {
      await store.applyActions([{ type: 'open_panel', panel: 'camera' }, sketch]);
      await vi.advanceTimersByTimeAsync(3000);
      expect(read).not.toHaveBeenCalled(); // the browser asks for permission
      store.lens = lens;
      store.camera.set('on');
      await vi.advanceTimersByTimeAsync(200);
      expect(read.mock.calls).toEqual([[{ name: 'Lake Road', substation: 'RVSD', voltage_kv: 11 }]]);
      store.closePanel('camera');
      await store.applyActions([{ type: 'open_panel', panel: 'camera' }, sketch]);
      store.closePanel('camera'); // permission refused
      await vi.advanceTimersByTimeAsync(CAMERA_WAIT_MS);
      await store.applyActions([{ type: 'open_panel', panel: 'camera' }, sketch]);
      await vi.advanceTimersByTimeAsync(CAMERA_WAIT_MS + 200); // no answer to the browser's question
      store.camera.set('on');
      await vi.advanceTimersByTimeAsync(200);
      expect(read).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
    expect(store.sldVersion()).toBe(version); // nothing to draw anew
  });

  it('the list of what can be said opens and closes like a panel, with the assistant it belongs to', async () => {
    store.toggleChat();
    await store.applyActions([{ type: 'open_panel', panel: 'help' }]);
    expect([store.voiceHelpOpen(), store.chatCollapsed()]).toEqual([true, false]);
    await store.applyActions([{ type: 'close_panel', panel: 'help' }]);
    expect(store.voiceHelpOpen()).toBe(false);
    store.openPanel('help');
    store.closePanel('all');
    expect(store.voiceHelpOpen()).toBe(false);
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
    store.setActiveFeeder('F1');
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
    store.setActiveFeeder('F1');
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

describe('Study diagram links', () => {
  it('opens the study feeder and queues the named transformer for the new diagram', async () => {
    const { store, commands } = setup();
    store.layoutPanels(390);
    store.toggleChat();
    const chat = TestBed.inject(ChatService);
    await chat.handleUiAction({
      type: 'focus_feeder', humanFriendlyMessage: 'Show T5 in schematic',
      params: { feeder: 'F1', view: 'schematic', element: 'transformer:T5' },
    });
    expect(store.panelOpen()).toBe(false);
    expect(store.activeFeeder()).toBe('F1');
    expect(store.view()).toBe('schematic');
    expect(store.selected()).toEqual({ type: 'transformer', id: 'T5' });
    expect(store.outlineWaiting).toEqual({ ids: ['transformer:T5'], quiet: true });
    expect(commands.at(-1)).toMatchObject({ kind: 'highlight', ids: ['transformer:T5'] });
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
    store.setActiveFeeder('F1');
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

describe('WorkspaceStore: the data of the map', () => {
  let asked: { code: string; answer: Subject<FeatureCollection> }[];
  let store: WorkspaceStore;
  let commands: MapCommand[];
  const settle = () => new Promise((done) => setTimeout(done));
  const answer = async (code: string, fc: FeatureCollection | null = geojson([1, 2, 3, 4])) => {
    const open = asked.find((a) => a.code === code && !a.answer.closed)!.answer;
    if (fc) {
      open.next(fc);
      open.complete();
    } else open.error(new Error('503'));
    open.unsubscribe();
    await settle();
  };
  const codes = () => asked.map((a) => a.code);

  beforeEach(() => {
    asked = [];
    const api = {
      geojson: (code: string): Observable<FeatureCollection> => {
        const answer = new Subject<FeatureCollection>();
        asked.push({ code, answer });
        return answer.asObservable();
      },
    };
    globalThis.localStorage?.clear();
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({ providers: [{ provide: ApiService, useValue: api }] });
    store = TestBed.inject(WorkspaceStore);
    commands = [];
    store.mapCommands.subscribe((c) => commands.push(c));
  });

  it('asks for a feeder once, also when it is needed again before the answer has come', async () => {
    store.mapSelection.set(new Set(['F1', 'F2']));
    void store.syncMapDetails();
    void store.focusFeeder('F1', 'geo');
    void store.setView('geo');
    expect(codes().sort()).toEqual(['F1', 'F2']);
    await answer('F1');
    await answer('F2');
    expect(store.activeGeojson()).not.toBeNull();
    expect(store.mapDetails()).not.toBeNull();
    await store.focusFeeder('F2', 'geo');
    expect(asked).toHaveLength(2);
  });

  it('asks again after a failure', async () => {
    void store.focusFeeder('F1', 'geo');
    await answer('F1', null);
    expect(store.toast()?.tone).toBe('error');
    void store.focusFeeder('F1', 'geo');
    expect(codes()).toEqual(['F1', 'F1']);
  });

  it('loads many feeders a few at a time, and stops when others are ticked', async () => {
    store.mapSelection.set(new Set(['F1', 'F2', 'F3', 'F4', 'F5', 'F6']));
    void store.syncMapDetails();
    expect(codes()).toEqual(['F1', 'F2', 'F3', 'F4']);
    await answer('F2');
    expect(codes()).toEqual(['F1', 'F2', 'F3', 'F4', 'F5']);
    store.setSelected('geo', ['F1', 'F3', 'F4', 'F5', 'F6'], false);
    await settle();
    expect(store.mapDetails()?.features).toEqual([]); // F2, which is there already
    for (const code of ['F1', 'F3', 'F4', 'F5']) await answer(code);
    expect(codes()).not.toContain('F6');
  });

  it('turns the map to 3D and back without loading or moving anything', async () => {
    void store.focusFeeder('F1', 'geo');
    await answer('F1');
    commands.length = 0;
    await store.setView('geo', null, true);
    expect([store.view(), store.threeD()]).toEqual(['geo', true]);
    await store.setView('geo');
    expect([store.view(), store.threeD()]).toEqual(['geo', false]);
    expect(asked).toHaveLength(1);
    expect(commands).toEqual([]);
  });

  it('opens 3D from the diagram in the street instead of framing the feeder', async () => {
    void store.focusFeeder('F1', 'schematic');
    void store.setView('geo', null, true);
    await answer('F1');
    expect(store.threeD()).toBe(true);
    expect(store.activeGeojson()).not.toBeNull();
    expect(commands).toEqual([]);
    await store.setView('schematic');
    expect(store.threeD()).toBe(false);
  });
});
