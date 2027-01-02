import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';

import { Finding } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';

/** Validation findings of the active feeder; click one to highlight it on the map. */
@Component({
  selector: 'app-findings-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (store.findings().length) {
      <section [class.min]="minimised()" [class.lifted]="!store.toolbarCollapsed()">
        <header>
          <button type="button" class="title" (click)="minimised.set(!minimised())">
            {{ store.findingsSource() }} · {{ store.activeFeederNode()?.name || store.activeFeeder() }}
            <br>
            <span class="e">{{ counts().error }} errors</span> · <span class="w">{{ counts().warning }} warnings</span>
          </button>
          <button type="button" class="x" aria-label="Close" (click)="store.clearFindings()">&times;</button>
        </header>
        @if (!minimised()) {
          <ul>
            @for (f of store.findings(); track $index) {
              <li [class]="f.severity" [class.on]="active() === $index" (click)="show(f, $index)"
                [title]="f.element_ids.length ? 'Show where on the map / diagram' : 'Applies to the whole feeder'">
                <span class="dot"></span>
                <div><code>{{ f.rule_id }}</code> {{ f.message }}</div>
              </li>
            }
          </ul>
        }
      </section>
    }
  `,
  styles: `
    section { position: absolute; left: 10px; bottom: 36px; width: 380px; max-height: 40%; display: flex; flex-direction: column; z-index: 3;
      background: #fff; border: 1px solid #e3e6ea; border-radius: 10px; box-shadow: 0 8px 24px rgba(20, 30, 40, .14); font-size: 12.5px; }
    /* the open bottom toolbar (map-toolbar: 26px + bar + hint pill, about 130px) keeps its room; folded, only its chip */
    section.lifted { bottom: var(--tools-clearance, 136px); max-height: calc(40% + 36px - var(--tools-clearance, 136px)); min-height: 0; }
    /* both positions keep the panel's top at or below 60% - 36px of the map height; the study legend
       (map-view .study-legend.with-findings) stops above that line */
    header { display: flex; align-items: center; padding: 8px 10px; border-bottom: 1px solid #eef0f2; }
    .title { flex: 1; overflow-wrap: anywhere; text-align: left; border: 0; background: none; font: inherit; font-weight: 600; cursor: pointer; }
    .e { color: #e03131; } .w { color: #e8590c; }
    .x { border: 0; background: none; font-size: 18px; cursor: pointer; color: var(--muted); }
    ul { list-style: none; margin: 0; padding: 4px; overflow: auto; }
    li { display: flex; gap: 8px; padding: 6px; border-radius: 6px; cursor: pointer; align-items: flex-start; }
    li:hover { background: #f5f6f8; }
    li.on { background: #fff4e6; box-shadow: inset 3px 0 0 #f08c00; }
    li.error.on { background: #fff5f5; box-shadow: inset 3px 0 0 #e03131; }
    .dot { width: 8px; height: 8px; border-radius: 50%; margin-top: 4px; flex: none; background: #adb5bd; }
    .error .dot { background: #e03131; } .warning .dot { background: #f08c00; } .info .dot { background: #4dabf7; }
    code { font-size: 11px; background: #f1f3f5; padding: 0 4px; border-radius: 3px; }
  `,
})
export class FindingsPanelComponent {
  protected readonly store = inject(WorkspaceStore);
  protected readonly minimised = this.store.findingsMinimised; // in the store: voice and agents can unfold it
  protected readonly active = signal<number | null>(null);
  protected readonly counts = computed(() => {
    const c = { error: 0, warning: 0, info: 0 };
    for (const f of this.store.findings()) c[f.severity]++;
    return c;
  });

  /** Highlight what the finding names: on the map (map view) or selected and framed in the SLD (Schematic view). */
  protected show(f: Finding, index: number): void {
    this.active.set(index);
    this.store.mapCommands.next({ kind: 'highlight', ids: f.element_ids, severity: f.severity });
  }
}
