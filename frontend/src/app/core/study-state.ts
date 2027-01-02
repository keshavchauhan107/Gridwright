import { computed, signal } from '@angular/core';

import { Finding, StudyOverlay, StudyRun, StudyTable } from './models';

/** A Gridwright Study as the map shows it: one overlay of a run, and what else the run offers. */
export interface StudyView {
  overlay: StudyOverlay;
  names: string[];
  levels: number[];
  /** Overlays that exist at other load levels than `levels`. */
  levelsOf: Record<string, number[]>;
  /** The study's main table (shown in the legend; a row flies to its element). */
  table: StudyTable | null;
  run: StudyRun;
}

/** The load level to ask for: an overlay may exist at others only (hosting at light load, power flow at peak); null: its own. */
export function levelFor(levelsOf: Record<string, number[]> | undefined, overlay: string, level: number | null | undefined): number | null {
  const levels = levelsOf?.[overlay];
  return level !== null && level !== undefined && (!levels || levels.includes(level)) ? level : null;
}

/** What a study result (gridwright-study/docs/contracts/study-result.schema.json) says about where it came from. */
export function runOf(result: Record<string, any>): StudyRun {
  const findings: Finding[] = ('delta' in result ? result['violations_new'] : result['violations']) ?? [];
  return {
    study_id: result['study_id'],
    study_types: result['study_types'] ?? [],
    scenario_name: result['scenario_name'] ?? null,
    created: result['created'] ?? null,
    input_revision: result['input_revision'] ?? null,
    network_state: result['network_state'] ?? 'unknown',
    engine_version: result['engine']?.['version'] ?? null,
    service_version: result['service_version'] ?? null,
    rerun_of: result['rerun_of'] ?? null,
    assumptions: result['assumptions'] ?? [],
    findings: findings.length,
  };
}

/**
 * The study on the map. A result of the network as it is now is the current one. Any other result opens over it as an
 * earlier one and never takes its place, so closing it brings the current result back.
 */
export class StudyState {
  readonly current = signal<StudyView | null>(null);
  readonly earlier = signal<StudyView | null>(null);
  readonly shown = computed(() => this.earlier() ?? this.current());
  /** The study being run again. */
  readonly rerunning = signal<string | null>(null);
  private request: object | null = null;

  /** Ask for a study; an answer counts only while `isLatest`: until the next one, a close, an edit or another feeder. */
  begin(): object {
    return (this.request = {});
  }

  isLatest(request: object): boolean {
    return request === this.request;
  }

  /** Keep a request through the feeder switch that it made itself. */
  keep(request: object): void {
    this.request = request;
  }

  /** Returns false when it is an earlier result. The current one turns out to be that when the network was edited elsewhere. */
  show(view: StudyView): boolean {
    const current = view.run.network_state === 'current';
    if (current) this.current.set(view);
    else if (this.current()?.run.study_id === view.run.study_id) this.current.set(null);
    this.earlier.set(current ? null : view);
    return current;
  }

  /** Back to the current result, if there is one. */
  closeEarlier(): void {
    this.request = null;
    this.earlier.set(null);
  }

  clear(): void {
    this.request = null;
    this.current.set(null);
    this.earlier.set(null);
  }
}
