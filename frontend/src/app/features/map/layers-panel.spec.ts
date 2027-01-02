import { TestBed } from '@angular/core/testing';
import { NEVER, of, Subject, throwError } from 'rxjs';
import { describe, expect, it, vi } from 'vitest';

import { ApiService } from '../../core/api.service';
import { WorkspaceStore } from '../../core/workspace.store';
import { TreeNode } from '../../core/models';
import { availability, LayersPanelComponent, prune } from './layers-panel.component';

const feeder = (code: string, extra: Partial<TreeNode> = {}): TreeNode => ({ level: 'feeder', code, name: code, children: [], ...extra });
const branch = (level: TreeNode['level'], code: string, children: TreeNode[]): TreeNode => ({ level, code, name: code, children });

describe('Network hierarchy recovery', () => {
  const offline = throwError(() => new Error('503'));
  const geometry = { type: 'FeatureCollection', features: [], bbox: null, properties: { view: 'geo' } };
  function setup() {
    globalThis.localStorage?.clear();
    const api = {
      meta: () => of({}), tree: vi.fn(), overview: vi.fn().mockReturnValue(of(geometry)),
      gridOverview: vi.fn().mockReturnValue(of(geometry)), geojson: vi.fn().mockReturnValue(of(geometry)),
    };
    TestBed.configureTestingModule({ providers: [{ provide: ApiService, useValue: api }] });
    const fixture = TestBed.createComponent(LayersPanelComponent);
    const store = TestBed.inject(WorkspaceStore);
    const panel: HTMLElement = fixture.nativeElement;
    const text = () => { fixture.detectChanges(); return panel.textContent; };
    return { api, fixture, store, panel, text };
  }

  it('reserves the empty state for a successful response and retries a failed first load', async () => {
    const { api, store, panel, fixture, text } = setup();
    api.tree.mockReturnValueOnce(offline).mockReturnValue(of([]));
    const loading = store.refreshTree();
    expect(text()).not.toContain('No feeders yet');
    await loading;
    expect(text()).toContain('Could not load');
    expect(text()).not.toContain('No feeders yet');
    panel.querySelector<HTMLButtonElement>('button.retry')!.click();
    await fixture.whenStable();
    expect(text()).toContain('No feeders yet');
    expect(api.tree).toHaveBeenCalledTimes(2);
  });

  it('retains the last good hierarchy and selection through failure and recovery', async () => {
    const { api, store, text } = setup();
    api.tree.mockReturnValueOnce(of([feeder('A')])).mockReturnValueOnce(offline).mockReturnValue(of([feeder('A'), feeder('B')]));
    await store.refreshTree();
    await store.focusFeeder('A');
    await store.refreshTree();
    expect(text()).toContain('Last updated');
    expect(store.activeFeeder()).toBe('A');
    expect(store.mapSelection().has('A')).toBe(true);
    await store.refreshTree();
    expect(text()).not.toContain('Last updated');
    expect(store.activeFeeder()).toBe('A');
    expect(store.feeders().map(f => f.code)).toEqual(['A', 'B']);
  });

  it('ignores an older tree that arrives after a newer refresh', async () => {
    const { api, store } = setup();
    const older = new Subject<TreeNode[]>();
    api.tree.mockReturnValueOnce(older).mockReturnValue(of([feeder('B')]));
    const first = store.refreshTree();
    await store.refreshTree();
    older.next([feeder('A')]);
    await first;
    expect(store.feeders().map(f => f.code)).toEqual(['B']);
  });

  it('offers recovery when a hierarchy request never completes', async () => {
    const { api, store, text } = setup();
    vi.useFakeTimers();
    try {
      api.tree.mockReturnValue(NEVER);
      const loading = store.refreshTree();
      await vi.advanceTimersByTimeAsync(30001);
      expect(text()).toContain('Retry');
      await loading;
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps overview failures separate from a successful tree and retries them', async () => {
    const { api, store, panel, fixture, text } = setup();
    api.tree.mockReturnValue(of([feeder('A')]));
    api.overview.mockReturnValueOnce(offline);
    await store.refreshTree();
    expect(text()).toContain('Map overview');
    expect(text()).not.toContain('No feeders yet');
    expect(store.gridOverview()).toBe(geometry);
    panel.querySelector<HTMLButtonElement>('button.retry')!.click();
    await fixture.whenStable();
    expect(store.overview()).toBe(geometry);
    expect(api.tree).toHaveBeenCalledTimes(1);
    expect(api.gridOverview).toHaveBeenCalledTimes(1);
  });

  it('clears a removed feeder only after a successful refresh', async () => {
    const { api, store, text } = setup();
    api.tree.mockReturnValueOnce(of([feeder('A')])).mockReturnValueOnce(of(null)).mockReturnValue(of([]));
    await store.refreshTree();
    await store.focusFeeder('A');
    await store.refreshTree();
    expect(store.activeFeeder()).toBe('A');
    expect(text()).toContain('Last updated');
    await store.refreshTree();
    expect(store.activeFeeder()).toBeNull();
    expect(store.mapSelection().size).toBe(0);
    expect(text()).toContain('No feeders yet');
  });
});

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
      branch('region', 'R1', [
        branch('sub_region', 'S1', [branch('substation', 'SS1', [feeder('F1', { mode: 'geo' })])]),
        branch('sub_region', 'S2', [branch('substation', 'SS2', [feeder('F2', { mode: 'schematic' })])]),
      ]),
    ];
    const sldOnly = prune(tree, (f) => availability(f) === 'sld');
    expect(sldOnly.map((c) => c.children.map((d) => d.code))).toEqual([['S2']]);
    expect(prune(tree, () => false)).toEqual([]);
    expect(tree[0].children.length).toBe(2); // the input tree is not changed
  });
});
