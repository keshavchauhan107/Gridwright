/**
 * Port of the React original's `components/PropertyPanel.tsx`.
 *
 * Right-panel property editor — minimal by design. Shows only what the user
 * needs to *configure* (name, note, kind-specific state). Transformations
 * (rotate/mirror/delete) live on the contextual floating toolbar; type label
 * lives in the panel header.
 *
 * This is only the panel *body*: `sld-right-panel` hosts it under its title
 * row. The host is `display: contents`, so each inspector's root `<div>` is a
 * flex item of the panel, as in the original. The per-object inspectors live
 * in `./property/`.
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
} from '@angular/core';
import { soleSelectedAnnotation } from '../../core/store';
import { SldI18n } from '../i18n/i18n.service';
import { select, shallowEqual } from '../store/store-signal';
import { SldAnnotationInspector } from './property/annotation-inspector';
import { SldBusInspector, SldJunctionInspector } from './property/bus-junction-inspectors';
import { SldElementInspector } from './property/element-inspector';
import { SldNodeInspector, SldWireInspector } from './property/wire-node-inspectors';

type View =
  | { kind: 'wire' | 'node' | 'annotation' | 'bus' | 'junction' | 'element'; id: string }
  | { kind: 'empty' }
  | { kind: 'multi'; n: number }
  | { kind: 'none' };

@Component({
  selector: 'sld-property-panel',
  imports: [
    SldWireInspector,
    SldNodeInspector,
    SldAnnotationInspector,
    SldBusInspector,
    SldJunctionInspector,
    SldElementInspector,
  ],
  template: `
    <!--
      Every inspector is keyed by the id it edits (the one-item @for below), so
      a selection change re-creates it: a draft typed for one object can never
      be shown for, or committed to, the next one. The destroyed fields commit
      what they hold to the object they were editing (see \`createDraft\`).
    -->
    @switch (view().kind) {
      @case ('wire') {
        @for (id of key(); track id) {
          <sld-prop-wire [wireId]="id" />
        }
      }
      @case ('node') {
        @for (id of key(); track id) {
          <sld-prop-node [nodeId]="id" />
        }
      }
      @case ('annotation') {
        @for (id of key(); track id) {
          <sld-prop-annotation [annId]="id" />
        }
      }
      @case ('bus') {
        @for (id of key(); track id) {
          @if (bus(); as b) {
            <sld-prop-bus [bus]="b" />
          }
        }
      }
      @case ('junction') {
        @for (id of key(); track id) {
          @if (junction(); as j) {
            <sld-prop-junction [junction]="j" />
          }
        }
      }
      @case ('element') {
        @for (id of key(); track id) {
          <sld-prop-element [elementId]="id" />
        }
      }
      @case ('empty') {
        <div class="px-4 py-5 text-center text-xs text-muted-foreground">
          {{ i18n.t('props.empty') }}
        </div>
      }
      @case ('multi') {
        <div class="px-4 py-5 text-center text-xs text-muted-foreground">
          {{ i18n.t('props.multi', { n: multiCount() }) }}
        </div>
      }
    }
  `,
  host: { class: 'contents' },
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class SldPropertyPanel {
  protected readonly i18n = inject(SldI18n);

  private readonly selection = select((s) => s.selection);
  private readonly elements = select((s) => s.diagram.elements);
  private readonly buses = select((s) => s.diagram.buses);
  private readonly junctions = select((s) => s.diagram.junctions);
  private readonly selectedNode = select((s) => s.selectedNode);
  private readonly selectedWire = select((s) => s.selectedWire);
  private readonly selectedAnnotations = select((s) => s.selectedAnnotations);
  private readonly soleAnnotation = select(soleSelectedAnnotation);

  protected readonly view = computed<View>(
    () => {
      const selectedWire = this.selectedWire();
      if (selectedWire) return { kind: 'wire', id: selectedWire };
      const selectedNode = this.selectedNode();
      if (selectedNode) return { kind: 'node', id: selectedNode };
      const soleAnnotation = this.soleAnnotation();
      if (soleAnnotation) return { kind: 'annotation', id: soleAnnotation };

      // Mixed / multi selections get a plain count. There is no bulk editing
      // for anything, so the only requirement is that a mixed set doesn't
      // fall through to a single-object editor.
      const selection = this.selection();
      const total = selection.length + this.selectedAnnotations().length;
      if (total === 0) return { kind: 'empty' };
      if (total > 1) return { kind: 'multi', n: total };

      const id = selection[0];
      if ((this.buses() ?? []).some((b) => b.id === id)) return { kind: 'bus', id };
      if ((this.junctions() ?? []).some((j) => j.id === id)) return { kind: 'junction', id };
      if (this.elements().some((e) => e.id === id)) return { kind: 'element', id };
      return { kind: 'none' };
    },
    { equal: shallowEqual },
  );

  /** One-item list of the edited id: `@for … track id` re-creates on change. */
  protected readonly key = computed(
    () => {
      const v = this.view();
      return 'id' in v ? [v.id] : [];
    },
    { equal: shallowEqual },
  );
  protected readonly multiCount = computed(() => {
    const v = this.view();
    return v.kind === 'multi' ? v.n : 0;
  });

  protected readonly bus = computed(() => {
    const v = this.view();
    return v.kind === 'bus' ? (this.buses() ?? []).find((b) => b.id === v.id) : undefined;
  });
  protected readonly junction = computed(() => {
    const v = this.view();
    return v.kind === 'junction'
      ? (this.junctions() ?? []).find((j) => j.id === v.id)
      : undefined;
  });
}
