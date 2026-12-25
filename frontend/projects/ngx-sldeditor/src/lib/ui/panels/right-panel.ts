/**
 * `<sld-right-panel>` — port of the React original's
 * `components/RightPanel.tsx`: the floating glass panel at the top-right that
 * shows the property panel (or the sheet inspector for a selected sheet)
 * whenever something is selected, and nothing otherwise.
 *
 * Same title rules, same tier behaviour (narrower and lower at `dense`, where
 * the top bar takes the top-right corner), same `--ole-*-inset` contract: a
 * host reserves room for its own chrome by setting the inset variables on any
 * ancestor, and `--ole-right-panel-reserve` keeps room below the panel for
 * the view toolbar.
 *
 * The host element is `display: contents`; the `<aside>` is the original's.
 * The host's `sldInspectorSection` renders inside the element property panel
 * (see `property/element-inspector.ts`).
 */

import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';
import { libraryById } from '../../core/element-library';
import { atLeast } from '../../core/hooks/editor-tier';
import { termKey } from '../../core/i18n/circuit-terms';
import { annotationKind, isCircuitDiagram } from '../../core/model';
import { soleSelectedAnnotation } from '../../core/store';
import { SldEditorContext } from '../editor/editor-context';
import { SldI18n } from '../i18n/i18n.service';
import { cn } from '../shared/cn';
import { select } from '../store/store-signal';
import { SldPropertyPanel } from './property-panel';
import { SldSheetInspector } from './sheet-inspector';

// A lookup rather than a ternary chain: the chain's `else` branch silently
// titled every unknown kind "TEXT", which is how a freshly drawn ellipse came
// out labelled TEXT.
const ANN_TITLE = {
  rect: 'props.annRect',
  ellipse: 'props.annEllipse',
  line: 'props.annLine',
  table: 'props.annTable',
  text: 'props.annText',
} as const;

@Component({
  selector: 'sld-right-panel',
  imports: [SldPropertyPanel, SldSheetInspector],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'contents' },
  template: `
    @if (hasSubject()) {
      <!-- \`--ole-right-panel-reserve\`: room kept free below the panel for the
           view toolbar (default) — a host stacking its own floating buttons in
           that corner raises it so they never cover the panel's last rows. -->
      <aside
        [class]="asideClass()"
        [style.top]="docked() ? null : top()"
        [style.right]="docked() ? null : right"
        [style.max-height]="docked() ? null : maxHeight()"
      >
        <div class="flex items-center gap-1.5 border-b border-border/40 px-3 py-2">
          <span
            class="flex-1 truncate text-[11px] font-semibold uppercase tracking-wide text-muted-foreground"
          >
            {{ title() }}
          </span>
          @if (count() !== null) {
            <span
              class="rounded bg-muted/50 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-muted-foreground/80"
            >
              {{ i18n.t('props.nSelected', { n: count()! }) }}
            </span>
          }
        </div>
        <!-- Keyed so a half-typed title-block field can never commit into the
             next sheet the user clicks. -->
        @for (sid of sheetKey(); track sid) {
          <sld-sheet-inspector [sheetId]="sid" />
        } @empty {
          <sld-property-panel />
        }
      </aside>
    }
  `,
})
export class SldRightPanel {
  /** Render inside a host's side panel instead of floating over the canvas (ngx-sldeditor addition). */
  readonly docked = input(false);
  protected readonly ctx = inject(SldEditorContext);
  protected readonly i18n = inject(SldI18n);

  private readonly selection = select((s) => s.selection);
  private readonly selectedNode = select((s) => s.selectedNode);
  private readonly selectedWire = select((s) => s.selectedWire);
  private readonly selectedAnnotations = select((s) => s.selectedAnnotations);
  private readonly soleAnnotation = select(soleSelectedAnnotation);
  private readonly annotations = select((s) => s.diagram.annotations);
  private readonly elements = select((s) => s.diagram.elements);
  private readonly buses = select((s) => s.diagram.buses);
  private readonly circuit = select((s) => isCircuitDiagram(s.diagram));
  private readonly selectedSheet = select((s) => s.selectedSheet);
  private readonly sheets = select((s) => s.diagram.sheets);

  private readonly compactWidth = computed(() => atLeast(this.ctx.tier(), 'dense'));

  protected readonly asideClass = computed(() =>
    this.docked() ? 'ole-right-panel flex h-full w-full flex-col overflow-y-auto' : cn(
      'ole-glass ole-right-panel absolute z-10 flex flex-col overflow-hidden rounded-2xl border border-border shadow-sm',
      this.compactWidth() ? 'w-48' : 'w-56',
    ),
  );
  /** Nothing selected (docked hosts show their own hint). */
  readonly empty = computed(() => !this.hasSubject());
  protected readonly top = computed(
    () =>
      `calc(${this.compactWidth() ? '4.5rem' : '0.75rem'} + var(--ole-top-inset, 0px) + var(--ole-safe-top, 0px))`,
  );
  protected readonly right =
    'calc(0.75rem + var(--ole-right-inset, 0px) + var(--ole-safe-right, 0px))';
  protected readonly maxHeight = computed(
    () =>
      `calc(100% - ${this.compactWidth() ? '5.25rem' : '1.5rem'} - var(--ole-top-inset, 0px) - var(--ole-safe-top, 0px) - var(--ole-bottom-inset, 0px) - var(--ole-safe-bottom, 0px) - var(--ole-right-panel-reserve, 4.5rem))`,
  );

  // Selecting a sheet clears every other selection (setSelectedSheet), so it
  // is an exclusive mode. An id with no sheet behind it (the sheet was just
  // undone away) falls through to the normal empty-selection rule.
  private readonly sheetIndex = computed(() => {
    const id = this.selectedSheet();
    return id ? (this.sheets() ?? []).findIndex((sh) => sh.id === id) : -1;
  });

  protected readonly sheetKey = computed(() => {
    const id = this.selectedSheet();
    return id && this.sheetIndex() >= 0 ? [id] : [];
  });

  /** Anything to inspect (the original renders nothing otherwise). */
  protected readonly hasSubject = computed(
    () =>
      this.sheetIndex() >= 0 ||
      this.selection().length > 0 ||
      this.selectedAnnotations().length > 0 ||
      !!this.selectedNode() ||
      !!this.selectedWire(),
  );

  private readonly header = computed<{ title: string; count: number | null }>(() => {
    const t = (k: Parameters<SldI18n['t']>[0], p?: Parameters<SldI18n['t']>[1]) => this.i18n.t(k, p);
    const selection = this.selection();
    const selectedAnnotations = this.selectedAnnotations();
    const sheetIndex = this.sheetIndex();
    const soleAnnotation = this.soleAnnotation();
    if (sheetIndex >= 0) return { title: t('sheet.nameN', { n: sheetIndex + 1 }), count: null };
    if (this.selectedWire()) return { title: t('props.wire'), count: null };
    if (this.selectedNode()) return { title: t('props.node'), count: null };
    if (soleAnnotation) {
      const ann = (this.annotations() ?? []).find((a) => a.id === soleAnnotation);
      const kind = ann ? annotationKind(ann) : 'text';
      return { title: t(ANN_TITLE[kind]), count: null };
    }
    if (selection.length === 1 && selectedAnnotations.length === 0) {
      const id = selection[0];
      const bus = (this.buses() ?? []).find((b) => b.id === id);
      // A circuit diagram's bus is a supply rail.
      if (bus) return { title: bus.name ?? t(termKey('props.bus', this.circuit())), count: null };
      const el = this.elements().find((e) => e.id === id);
      if (el) {
        const lib = libraryById[el.kind];
        return { title: lib ? this.i18n.lib(`${lib.id}.name`, lib.name) : el.kind, count: null };
      }
      return { title: t('props.title'), count: null };
    }
    return { title: t('props.title'), count: selection.length + selectedAnnotations.length };
  });

  protected readonly title = computed(() => this.header().title);
  protected readonly count = computed(() => this.header().count);
}
