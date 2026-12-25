/**
 * Port of the React original's `canvas/AnnotationLayer.tsx`.
 *
 * Renders structural labels (element ID + showOnCanvas params) next to each
 * element. Labels are derived purely from `Element` data and the library
 * schema — they do not live in the diagram's serialized form.
 *
 * The label block is positioned at the world projection of the element's
 * `LibraryEntry.label` anchor (or a viewBox-derived fallback). Element
 * rotation moves the anchor accordingly, but the text itself is rendered
 * upright (no rotate on the text group) so labels stay readable.
 *
 * Visibility is governed by `DiagramFile.meta.labelMode`:
 *   - 'off' → no labels.
 *   - 'id'  → element name/ID only.
 *   - 'all' → ID plus each library param marked `showOnCanvas: true`.
 * Default when unset: 'all'.
 *
 * Type size comes from `DiagramFile.meta.labelFontSize`. The glyph size itself
 * is a stylesheet concern (`.ole-annotation-text`), so the document value is
 * published as the `--ole-label-font-size` custom property on this layer's
 * group and the stylesheet reads it — leaving the class free to be restyled by
 * a host and defaulting to 7px when the field is absent. The *geometry*
 * (baseline nudge, line stacking, wire-label offset) takes the same size as an
 * argument so the canvas can't drift from the SVG / DXF exporters.
 *
 * Wire labels (`Wire.label`, e.g. phase designations L1/L2/L3/N/PE) render
 * here too — anchored mid-wire via `placeWireLabel`, hidden at 'off'.
 *
 * Off-page connectors on a multi-sheet drawing get one derived line, "→ n/N"
 * (the partner's page), when the user typed no target — see
 * `continuationSheetRefs`.
 *
 * The in-place name editor (`NameEditor` in the original) lives in
 * `element-name-editor.ts`.
 */

import { ChangeDetectionStrategy, Component, computed } from '@angular/core';
import type { LabelMode } from '../../../core/model';
import {
  continuationSheetRefs,
  fallbackAnchor,
  labelBlockWidth,
  labelLineHeight,
  labelLines,
  nameLines,
  placeLabel,
  resolveLabelFontSize,
} from '../../../core/lib/element-labels';
import { placeWireLabel } from '../../../core/lib/wire-labels';
import { inkClass } from '../../../core/lib/colors';
import { injectRuntime, select } from '../../store/store-signal';
import { SldElementNameEditor } from './element-name-editor';

type Anchor = 'start' | 'middle' | 'end';

interface EditorVm {
  editing: true;
  id: string;
  currentName: string;
  world: [number, number];
  anchor: Anchor;
}

interface LabelVm {
  editing: false;
  id: string;
  transform: string;
  anchor: Anchor;
  hitX: number;
  hitY: number;
  hitW: number;
  hitH: number;
  lines: { text: string; y: number }[];
}

interface WireLabelVm {
  id: string;
  x: number;
  y: number;
  anchor: Anchor;
  cls: string;
  text: string;
}

@Component({
  selector: 'g[sld-annotation-layer]',
  imports: [SldElementNameEditor],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'ole-annotation-layer',
    'pointer-events': 'none',
    '[style.--ole-label-font-size]': 'fontSizePx()',
  },
  template: `
    @for (item of items(); track item.id) {
      @if (item.editing) {
        <svg:foreignObject
          sld-element-name-editor
          [elementId]="item.id"
          [currentName]="item.currentName"
          [world]="item.world"
          [anchor]="item.anchor"
          [fontSize]="fontSize()"
        />
      } @else {
        <!-- The block is a drag target (SelectTool moves it and stores the
             delta as Element.labelOffset), so it gets a transparent rect
             behind the glyphs — hitting bare <text> means hitting the letter
             strokes themselves, which is far too fiddly to grab. Opting back
             into the pointer events this layer turns off wholesale is left to
             the stylesheet, which does it ONLY under the select tool: any other
             tool (or read-only, which attaches only pan) must keep clicking
             straight through the label to the canvas underneath it. -->
        <svg:g
          class="ole-annotation ole-element-label"
          [attr.data-element-label]="item.id"
          [attr.transform]="item.transform"
        >
          <!-- Inner group exists purely so SelectTool can park a live drag
               transform on it without clobbering the anchor translate
               above — a CSS transform would override the presentation
               attribute rather than compose with it. -->
          <svg:g data-element-label-body="">
            <svg:rect
              class="ole-element-label-hit"
              [attr.x]="item.hitX"
              [attr.y]="item.hitY"
              [attr.width]="item.hitW"
              [attr.height]="item.hitH"
            />
            @for (line of item.lines; track $index) {
              <svg:text
                x="0"
                [attr.y]="line.y"
                [attr.text-anchor]="item.anchor"
                class="ole-annotation-text"
              >{{ line.text }}</svg:text>
            }
          </svg:g>
        </svg:g>
      }
    }
    @for (w of wireLabels(); track w.id) {
      <svg:text
        [attr.data-wire-label]="w.id"
        [attr.x]="w.x"
        [attr.y]="w.y"
        [attr.text-anchor]="w.anchor"
        [attr.class]="w.cls"
      >{{ w.text }}</svg:text>
    }
  `,
})
export class SldAnnotationLayer {
  private readonly elements = select((s) => s.internal.elements);
  private readonly layout = select((s) => s.internal.layout);
  private readonly wireRenders = select((s) => s.internal.wireRenders);
  private readonly mode = select<LabelMode>((s) => s.diagram.meta?.labelMode ?? 'all');
  protected readonly fontSize = select((s) => resolveLabelFontSize(s.diagram.meta?.labelFontSize));
  private readonly editingElement = select((s) => s.editingElement);
  private readonly sheets = select((s) => s.diagram.sheets);
  // Live data (viewer only): a `label.text` binding replaces the whole block,
  // a hidden element takes its label with it.
  private readonly runtime = injectRuntime();

  protected readonly fontSizePx = computed(() => `${this.fontSize()}px`);

  private readonly sheetRefs = computed(() =>
    continuationSheetRefs(this.elements().values(), this.layout(), this.sheets()),
  );

  protected readonly items = computed<(EditorVm | LabelVm)[]>(() => {
    const layout = this.layout();
    const mode = this.mode();
    const fontSize = this.fontSize();
    const editingElement = this.editingElement();
    const sheetRefs = this.sheetRefs();
    const runtime = this.runtime().props;
    const lineHeight = labelLineHeight(fontSize);

    const out: (EditorVm | LabelVm)[] = [];
    for (const re of this.elements().values()) {
      const place = layout.get(re.element.id);
      if (!place || !re.libraryDef) continue;
      const rt = runtime[re.element.id];
      if (rt?.visible === false) continue;
      const anchor = re.libraryDef.label ?? fallbackAnchor(re.libraryDef, fontSize);
      const lines =
        rt?.labelText !== undefined
          ? nameLines(rt.labelText, '')
          : labelLines(re, mode, sheetRefs.get(re.element.id));
      const { world, textAnchor, dy } = placeLabel(
        anchor,
        re.libraryDef,
        place,
        Math.max(1, lines.length),
        fontSize,
        re.element.labelOffset,
      );
      if (editingElement === re.element.id) {
        out.push({
          editing: true,
          id: re.element.id,
          currentName: re.element.name?.trim() || re.element.id,
          world: [world[0], world[1]],
          anchor: textAnchor,
        });
        continue;
      }
      if (mode === 'off') continue;
      if (lines.length === 0) continue;
      const blockW = labelBlockWidth(lines, fontSize);
      const blockX = textAnchor === 'middle' ? -blockW / 2 : textAnchor === 'end' ? -blockW : 0;
      out.push({
        editing: false,
        id: re.element.id,
        transform: `translate(${world[0]} ${world[1]})`,
        anchor: textAnchor,
        hitX: blockX - 2,
        hitY: dy - fontSize,
        hitW: blockW + 4,
        hitH: lines.length * lineHeight + fontSize * 0.4,
        lines: lines.map((text, i) => ({ text, y: dy + i * lineHeight })),
      });
    }
    return out;
  });

  protected readonly wireLabels = computed<WireLabelVm[]>(() => {
    if (this.mode() === 'off') return [];
    const fontSize = this.fontSize();
    const out: WireLabelVm[] = [];
    for (const r of this.wireRenders().values()) {
      const label = r.label?.trim();
      if (!label) continue;
      const placed = placeWireLabel(r.path, fontSize);
      if (!placed) continue;
      out.push({
        id: r.wireId,
        x: placed.world[0],
        y: placed.world[1],
        anchor: placed.textAnchor,
        // A wire label takes its wire's ink; an element's structural
        // label deliberately does not. The two look alike but say
        // different things. An element label is the device's IDENTITY
        // (QF1, 630 A), orthogonal to whatever the colour is coding —
        // which is why electrical CAD (EPLAN, SEE) keeps device tags
        // neutral while the conductors carry the voltage/potential
        // colours. A wire label is a phase designation (L1/L2/L3/N/PE),
        // and phase colour-coding is the canonical reason to colour a
        // conductor at all: here the text IS what the colour is saying,
        // so a black "L1" beside a brown conductor reads as a mistake.
        cls: [inkClass(r.color), 'ole-annotation-text'].filter(Boolean).join(' '),
        text: label,
      });
    }
    return out;
  });
}
