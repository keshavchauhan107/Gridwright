/**
 * Right-panel inspector for a drawing sheet (图纸页): paper, frame scale,
 * how big the labels come out on paper, the title block, and page actions.
 * Port of the React original's `components/SheetInspector.tsx` (same markup
 * and classes; `Field`, `SegRow` and `TextRow` are the property panel's).
 *
 * The title block is filled in here, not on the canvas, because the old
 * annotation frame made users edit it cell by cell — and because half of it
 * (project, client, designer, checker) is the same on every sheet, which a
 * per-sheet table cannot express.
 *
 * The pure `sheetOverflowIds` lives in `./sheet-overflow` (tested there).
 */

import { ChangeDetectionStrategy, Component, computed, inject, input } from '@angular/core';
import { useHostActions } from '../../core/hooks/use-host-actions';
import type { LocaleKey } from '../../core/i18n';
import {
  clampSheetScale,
  DEFAULT_LABEL_FONT,
  formatSheetScale,
  labelFontForPrint,
  NICE_SCALES,
  PAPER_LABEL,
  PAPER_ORDER,
  PRINT_TEXT_MIN_MM,
  PRINT_TEXT_TARGET_MM,
  printedMm,
  SHEET_OWN_FIELDS,
  SHEET_SHARED_FIELDS,
  type PaperId,
  type SheetOrientation,
} from '../../core/model';
import { SldI18n } from '../i18n/i18n.service';
import { cn } from '../shared/cn';
import { fromStore, injectEditorStore, select } from '../store/store-signal';
import { SldPropField, SldSegRow, SldTextRow, type SegOption } from './property/fields';
import { sheetOverflowIds } from './sheet-overflow';

export { sheetOverflowIds } from './sheet-overflow';

/** The store clamps `meta.labelFontSize` to this range (enlargeLabelsForPrint). */
const LABEL_FONT_MIN = 5;
const LABEL_FONT_MAX = 32;

/**
 * `Note`. Amber, not red: small print or a drawing past the frame is
 * something to fix before printing, not an error — and the fix is one button
 * away.
 */
function noteClass(tone: 'warn' | 'quiet'): string {
  return cn(
    'rounded-md px-2 py-1.5 text-[11px] leading-snug',
    tone === 'warn' ? 'bg-amber-500/10 text-amber-700 dark:text-amber-400' : 'text-muted-foreground',
  );
}

/**
 * `ActionButton`: full-width text button. Wraps instead of truncating:
 * "Enlarge frame to fit the drawing" in French or Arabic is longer than the
 * panel, and a truncated action reads as nothing.
 */
function actionClass(opts: { emphasis?: boolean; destructive?: boolean } = {}): string {
  return cn(
    'min-h-7 w-full min-w-0 flex-1 rounded-md border px-2 py-1 text-[11px] leading-tight transition-colors disabled:pointer-events-none disabled:opacity-40',
    opts.emphasis
      ? 'border-amber-500/50 text-foreground hover:bg-amber-500/10'
      : opts.destructive
        ? 'border-border/60 text-destructive hover:bg-destructive/10'
        : 'border-border/60 text-foreground hover:bg-accent',
  );
}

@Component({
  selector: 'sld-sheet-inspector',
  imports: [SldPropField, SldSegRow, SldTextRow],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { class: 'contents' },
  template: `
    @if (vm(); as v) {
      <div class="flex flex-col gap-2.5 overflow-y-auto px-3 py-3 text-xs">
        <sld-prop-seg-row
          [label]="i18n.t('sheet.paper')"
          [value]="v.sheet.paper"
          [options]="paperOptions"
          (changed)="update({ paper: $any($event) })"
        />
        <sld-prop-seg-row
          [label]="i18n.t('sheet.orientation')"
          [value]="v.sheet.orientation"
          [options]="orientationOptions()"
          (changed)="update({ orientation: $any($event) })"
        />
        <sld-prop-field [label]="i18n.t('sheet.frameScale')">
          <select
            [attr.aria-label]="i18n.t('sheet.frameScale')"
            (change)="update({ scale: +$any($event.target).value })"
            class="h-7 w-full min-w-0 rounded-md border border-border/60 bg-transparent px-1.5 text-[11px] tabular-nums"
          >
            @for (s of v.scaleOptions; track s) {
              <option [value]="s" [selected]="s === v.scale">{{ fmtScale(s) }}</option>
            }
          </select>
        </sld-prop-field>
        @if (v.overflow) {
          <div role="status" [class]="note.warn">{{ i18n.t('sheet.overflow') }}</div>
        }
        <button
          type="button"
          [class]="v.overflow ? action.emphasis : action.plain"
          (click)="st().fitSheet(v.sheet.id)"
        >
          {{ i18n.t('sheet.fit') }}
        </button>

        <!-- Legibility: the answer to "on A4 I can't read it". Always shown, so
             the number is familiar before it ever turns amber. -->
        <div class="flex flex-col gap-1.5">
          <div [attr.role]="v.small ? 'status' : null" [class]="v.small ? note.warn : note.quiet">
            {{ i18n.t('sheet.textHeight', { mm: v.mm }) }}
            @if (v.small) {
              <span class="mt-0.5 block">{{ i18n.t('sheet.textSmall', { target: v.target }) }}</span>
            }
          </div>
          @if (v.small && v.canEnlarge) {
            <button
              type="button"
              [class]="action.emphasis"
              (click)="st().enlargeLabelsForPrint(v.sheet.id)"
            >
              {{ i18n.t('sheet.enlargeLabels') }}
            </button>
          }
        </div>

        <div class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
          <div class="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            {{ i18n.t('sheet.own') }}
          </div>
          @for (k of ownFields; track k) {
            <sld-prop-text-row
              [label]="i18n.t(fieldKey(k))"
              [value]="$any(v.sheet)[k] ?? ''"
              [commit]="ownCommit(v.sheet.id, k)"
            />
          }
        </div>
        <div class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
          <div class="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
            {{ i18n.t('sheet.shared') }}
          </div>
          @for (k of sharedFields; track k) {
            <sld-prop-text-row
              [label]="i18n.t(fieldKey(k))"
              [value]="$any(v.shared)[k] ?? ''"
              [commit]="sharedCommit(k)"
            />
          }
        </div>

        <div class="mt-1 flex flex-col gap-1.5 border-t border-border/40 pt-2.5">
          @if (v.count > 1) {
            <div class="flex gap-1.5">
              <button
                type="button"
                [class]="action.plain"
                [disabled]="v.index === 0"
                (click)="st().reorderSheet(v.sheet.id, -1)"
              >
                {{ i18n.t('sheet.moveEarlier') }}
              </button>
              <button
                type="button"
                [class]="action.plain"
                [disabled]="v.index === v.count - 1"
                (click)="st().reorderSheet(v.sheet.id, 1)"
              >
                {{ i18n.t('sheet.moveLater') }}
              </button>
            </div>
          }
          @if (onExportSheet(); as exportSheet) {
            <button type="button" [class]="action.plain" (click)="exportSheet(v.sheet.id)">
              {{ i18n.t('sheet.export') }}
            </button>
          }
          <button type="button" [class]="action.destructive" (click)="st().removeSheet(v.sheet.id)">
            {{ i18n.t('sheet.delete') }}
          </button>
        </div>
      </div>
    }
  `,
})
export class SldSheetInspector {
  readonly sheetId = input.required<string>();

  protected readonly i18n = inject(SldI18n);
  private readonly store = injectEditorStore();
  protected readonly st = () => this.store.getState();

  protected readonly note = { warn: noteClass('warn'), quiet: noteClass('quiet') };
  protected readonly action = {
    plain: actionClass(),
    emphasis: actionClass({ emphasis: true }),
    destructive: actionClass({ destructive: true }),
  };
  protected readonly paperOptions: SegOption[] = PAPER_ORDER.map((p) => ({
    value: p,
    label: PAPER_LABEL[p],
  }));
  protected readonly orientationOptions = computed<SegOption[]>(() => [
    { value: 'landscape', label: this.i18n.t('sheet.landscape'), paper: 'landscape' },
    { value: 'portrait', label: this.i18n.t('sheet.portrait'), paper: 'portrait' },
  ]);
  protected readonly ownFields = SHEET_OWN_FIELDS;
  protected readonly sharedFields = SHEET_SHARED_FIELDS;
  protected readonly fmtScale = formatSheetScale;

  private readonly sheets = select((s) => s.diagram.sheets);
  private readonly diagram = select((s) => s.diagram);
  private readonly internal = select((s) => s.internal);
  protected readonly onExportSheet = fromStore(useHostActions, (s) => s.onExportSheet);

  protected readonly vm = computed(() => {
    const sheets = this.sheets() ?? [];
    const index = sheets.findIndex((sh) => sh.id === this.sheetId());
    const sheet = index >= 0 ? sheets[index] : undefined;
    if (!sheet) return null;
    const diagram = this.diagram();
    const overflow = sheetOverflowIds(diagram, this.internal(), sheet).length > 0;
    const scale = clampSheetScale(sheet.scale);
    // An off-list scale (an exact ratio past the last nice step, or a hand-
    // edited file) still has to show as the current value.
    const scaleOptions: number[] = (NICE_SCALES as readonly number[]).includes(scale)
      ? [...NICE_SCALES]
      : [...NICE_SCALES, scale].sort((x, y) => x - y);
    const labelFont = diagram.meta?.labelFontSize ?? DEFAULT_LABEL_FONT;
    const mm = printedMm(labelFont, scale);
    // "1,2 mm" in German: a millimetre figure is read, not parsed.
    const nf = new Intl.NumberFormat(this.i18n.locale(), {
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
    });
    return {
      sheet,
      index,
      count: sheets.length,
      overflow,
      scale,
      scaleOptions,
      mm: nf.format(mm),
      target: nf.format(PRINT_TEXT_TARGET_MM),
      small: mm < PRINT_TEXT_MIN_MM,
      // At large enlargements even the biggest label size the editor allows
      // is too small on paper; then the button would do nothing, so don't
      // offer it.
      canEnlarge:
        Math.min(LABEL_FONT_MAX, Math.max(LABEL_FONT_MIN, labelFontForPrint(scale))) > labelFont,
      shared: diagram.meta?.titleBlock ?? {},
    };
  });

  protected fieldKey(k: string): LocaleKey {
    return `sheet.field.${k}` as LocaleKey;
  }

  // Memoised per (sheet, field) so the row's `commit` input is stable.
  private readonly commits = new Map<string, (v: string) => void>();

  protected ownCommit(sheetId: string, k: (typeof SHEET_OWN_FIELDS)[number]): (v: string) => void {
    const key = `own:${sheetId}:${k}`;
    let fn = this.commits.get(key);
    if (!fn) {
      fn = (v) => this.st().updateSheet(sheetId, { [k]: v.trim() });
      this.commits.set(key, fn);
    }
    return fn;
  }

  protected sharedCommit(k: (typeof SHEET_SHARED_FIELDS)[number]): (v: string) => void {
    const key = `shared:${k}`;
    let fn = this.commits.get(key);
    if (!fn) {
      fn = (v) => this.st().updateTitleBlock({ [k]: v.trim() });
      this.commits.set(key, fn);
    }
    return fn;
  }

  protected update(patch: { paper?: PaperId; orientation?: SheetOrientation; scale?: number }): void {
    this.st().updateSheet(this.sheetId(), patch);
  }
}
