import { TestBed } from '@angular/core/testing';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ApiService } from '../../core/api.service';
import { WorkspaceStore } from '../../core/workspace.store';
import { MapToolbarComponent } from './map-toolbar.component';

describe('the toolbar at the bottom of the map', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('folds into its "Tools" tab and comes back, by voice as by a click', async () => {
    globalThis.localStorage?.clear(); // absent in some test environments
    vi.stubGlobal('ResizeObserver', class { observe(): void {} disconnect(): void {} });
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({ imports: [MapToolbarComponent], providers: [{ provide: ApiService, useValue: {} }] });
    const store = TestBed.inject(WorkspaceStore);
    const fixture = TestBed.createComponent(MapToolbarComponent);
    const host = fixture.nativeElement as HTMLElement;
    const tab = () => host.querySelector<HTMLButtonElement>('[data-testid=toolbar-chip]');
    const seen = () => {
      fixture.detectChanges();
      return { toolbar: !!host.querySelector('[role=toolbar]'), tab: !!tab() };
    };

    expect(seen()).toEqual({ toolbar: true, tab: false });
    await store.applyActions([{ type: 'close_panel', panel: 'map_toolbar' }]);
    expect(seen()).toEqual({ toolbar: false, tab: true });
    await store.applyActions([{ type: 'open_panel', panel: 'map_toolbar' }]);
    expect(seen()).toEqual({ toolbar: true, tab: false });

    store.toggleToolbar();
    expect(seen()).toEqual({ toolbar: false, tab: true });
    tab()!.click();
    expect(seen()).toEqual({ toolbar: true, tab: false });
  });
});
