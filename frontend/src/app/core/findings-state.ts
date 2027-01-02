import { signal } from '@angular/core';

import { Finding } from './models';

export type FindingsSource = 'Validation' | 'Study';

/**
 * The findings panel: one list that validation and studies both write. Whoever was asked last wins, whatever the order
 * of the answers, and clearing the list turns away everything asked before.
 */
export class FindingsState {
  readonly list = signal<Finding[]>([]);
  readonly source = signal<FindingsSource>('Validation');
  /** The panel is folded to its title bar. */
  readonly minimised = signal(false);
  private clock = 0;
  private written = 0;

  /** Taken when the findings are asked for. */
  ticket(): number {
    return ++this.clock;
  }

  isOpen(ticket: number): boolean {
    return ticket >= this.written;
  }

  publish(ticket: number, source: FindingsSource, findings: Finding[]): boolean {
    if (!this.isOpen(ticket)) return false;
    this.written = ticket;
    this.source.set(source);
    this.list.set(findings);
    return true;
  }

  clear(): void {
    this.written = ++this.clock;
    this.list.set([]);
  }

  /** Take the findings of one source off the panel; the other's stay, also those on their way. */
  drop(source: FindingsSource): void {
    if (this.source() === source) this.list.set([]);
  }
}
