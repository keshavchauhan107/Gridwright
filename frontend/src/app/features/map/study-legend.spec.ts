import { TestBed } from '@angular/core/testing';
import { NEVER, of } from 'rxjs';
import { describe, expect, it, vi } from 'vitest';

import { ApiService } from '../../core/api.service';
import type { NetworkState, StudyOverlay, StudyRun } from '../../core/models';
import type { StudyView } from '../../core/study-state';
import { WorkspaceStore } from '../../core/workspace.store';
import { StudyLegendComponent } from './study-legend.component';

const run = (id: string, state: NetworkState): StudyRun => ({
  study_id: id, study_types: ['powerflow'], scenario_name: '20 % more load', created: '2027-01-02T08:00:00+00:00',
  input_revision: 'a'.repeat(64), network_state: state, engine_version: 'DSS C-API Library version 0.14.5 revision x', service_version: '0.2.0',
  rerun_of: null, findings: 2, assumptions: [{ field: 'load_profile', value: 1 }, { field: 'x_r', value: 2 }, { field: 'x_r', value: 3 }],
});
const view = (id: string, state: NetworkState): StudyView => ({
  overlay: { study_id: id, name: 'voltage', feeder: 'A', legend: { kind: 'sequential', unit: 'pu', stops: [[0.9, '#f00'], [1, '#0f0']] }, values: [] } as StudyOverlay,
  names: ['loading', 'voltage'], levels: [1], levelsOf: {}, table: null, run: run(id, state),
});

function setup(api: unknown = {}) {
  TestBed.resetTestingModule();
  TestBed.configureTestingModule({ providers: [{ provide: ApiService, useValue: api }] });
  const store = TestBed.inject(WorkspaceStore);
  const fixture = TestBed.createComponent(StudyLegendComponent);
  const el = fixture.nativeElement as HTMLElement;
  const at = (id: string) => el.querySelector<HTMLElement>(`[data-testid="${id}"]`);
  const text = (id: string) => at(id)?.textContent?.replace(/\s+/g, ' ').trim();
  return { store, fixture, at, text };
}

describe('Study legend', () => {
  it('a current result says where it came from and offers no rerun', () => {
    const { store, fixture, at, text } = setup();
    store.study.show(view('st_1', 'current'));
    fixture.detectChanges();
    expect(at('study-earlier')).toBeNull();
    const about = text('study-about');
    for (const part of ['Power flow · 20 % more load', '2 Jan 2027', 'As it is now aaaaaaaaaaaa', 'OpenDSS 0.14.5, Gridwright Study 0.2.0', 'st_1'])
      expect(about).toContain(part);
    expect(text('study-assumptions')).toBe('3: load profile, x r');
  });

  it('an earlier result is marked, offers a rerun and goes back to the current one', () => {
    const { store, fixture, at, text } = setup({ rerunStudy: () => NEVER });
    store.study.show(view('st_old', 'changed'));
    fixture.detectChanges();
    expect(text('study-earlier')).toMatch(/^Earlier result The network was changed after this study ran on 2 Jan 2027, \d\d:\d\d\. Run again$/);
    expect(at('study-back')).toBeNull(); // nothing to go back to

    store.study.show(view('st_new', 'current'));
    store.study.show(view('st_old', 'changed'));
    const rerun = vi.spyOn(store, 'rerunStudy');
    fixture.detectChanges();
    at('study-rerun')!.click();
    fixture.detectChanges();
    expect(rerun).toHaveBeenCalledWith('st_old');
    expect(text('study-rerun')).toBe('Running…');
    expect((at('study-rerun') as HTMLButtonElement).disabled).toBe(true);
    at('study-back')!.click();
    fixture.detectChanges();
    expect(at('study-legend')!.dataset['study']).toBe('st_new');
    expect(at('study-earlier')).toBeNull();
  });

  it('lists the runs of the feeder when it is unfolded, and opens one', () => {
    const studies = vi.fn(() => of([run('st_2', 'current'), run('st_1', 'changed')]));
    const { store, fixture, at, text } = setup({ studies, study: () => NEVER });
    store.setActiveFeeder('A');
    store.study.show(view('st_2', 'current'));
    fixture.detectChanges();
    expect(studies).not.toHaveBeenCalled();
    const list = at('study-runs') as HTMLDetailsElement;
    list.open = true;
    list.dispatchEvent(new Event('toggle'));
    fixture.detectChanges();
    expect(studies).toHaveBeenCalledExactlyOnceWith('A');
    expect(text('study-run-st_2')).toContain('network as it is now');
    expect(text('study-run-st_1')).not.toContain('network as it is now');
    const open = vi.spyOn(store, 'showStudyOverlay');
    at('study-run-st_1')!.click();
    expect(open).toHaveBeenCalledWith('st_1', null, null, 'A');
  });
});
