/**
 * `<sld-top-bar>` — the top-left floating glass bar. Port of the original
 * demo's `src/demo/DemoTopBar.tsx` (File / Export menus, language toggle,
 * theme toggle), with the brand text (`config.title`) in front. The demo's
 * "viewer demo" link is demo-only and not ported.
 *
 * Feature flags: `header` (the whole bar — gated by the shell), `fileMenu`,
 * `exportMenu`, `localeSwitcher` (with more than one `locales`), `themeToggle`.
 * Positioned with the `--ole-top-inset` / `--ole-left-inset` host contract.
 */

import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { Check, Languages, Moon, Sun } from 'lucide';
import { persistTheme } from '../../core/hooks/use-theme';
import type { Locale } from '../../core/i18n';
import { SldEditorContext } from '../editor/editor-context';
import { SldI18n } from '../i18n/i18n.service';
import { buttonVariants } from '../shared/cn';
import { SldIconDirective } from '../shared/icon.component';
import { SldTooltip } from '../shared/tooltip';
import { select } from '../store/store-signal';
import { localeName } from './chrome-logic';
import { SldExportMenu } from './export-menu';
import { SldFileMenu } from './file-menu';
import { createPopover } from './popover';

@Component({
  selector: 'sld-top-bar',
  imports: [SldFileMenu, SldExportMenu, SldIconDirective, SldTooltip],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: {
    class: 'absolute z-20',
    '[style.top]': '"calc(0.75rem + var(--ole-top-inset, 0px) + var(--ole-safe-top, 0px))"',
    '[style.left]': '"calc(0.75rem + var(--ole-left-inset, 0px) + var(--ole-safe-left, 0px))"',
    '[style.display]': 'visible() ? null : "none"',
  },
  template: `
    <div class="ole-glass flex items-center gap-0.5 rounded-2xl border border-border p-1.5 shadow-sm" data-sld-top-bar>
      @if (title()) {
        <span class="truncate px-2 text-sm font-semibold text-foreground" data-sld-brand>{{ title() }}</span>
      }
      @if (showFile()) {
        <sld-file-menu />
      }
      @if (showExport()) {
        <sld-export-menu />
      }
      <!-- Host content (<sld-editor><… sldTopBar>), e.g. the app's own document controls. -->
      <ng-content />
      @if (showLocales() || showTheme()) {
        <div aria-hidden="true" class="mx-1 h-4 w-px bg-border"></div>
      }
      @if (showLocales()) {
        <ng-template #langTip>
          <div class="space-y-0.5">
            <div class="font-medium">{{ langLabel() }}</div>
            @if (zhEnToggle()) {
              <div class="text-muted-foreground">
                {{ locale() === 'zh' ? i18n.t('topbar.lang.currentChinese') : i18n.t('topbar.lang.currentEnglish') }}
              </div>
            }
          </div>
        </ng-template>
        <div class="relative">
          <button
            type="button"
            [class]="iconBtn"
            [sldTooltip]="langTip"
            [sldTooltipDisabled]="menu.isOpen('lang')"
            [attr.aria-label]="langLabel()"
            (click)="onLangClick()"
          >
            <svg [sldIcon]="Languages"></svg>
          </button>
          @if (menu.isOpen('lang')) {
            <div
              role="menu"
              class="ole-glass absolute left-0 top-full mt-1.5 min-w-40 rounded-md border border-border p-1 shadow-md"
            >
              @for (loc of locales(); track loc) {
                <button
                  type="button"
                  role="menuitemradio"
                  [attr.aria-checked]="loc === locale()"
                  class="flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-sm hover:bg-accent hover:text-accent-foreground [&>svg]:size-4"
                  (click)="pickLocale(loc)"
                >
                  <span class="flex-1">{{ names()[loc] }}</span>
                  @if (loc === locale()) {
                    <svg [sldIcon]="Check"></svg>
                  }
                </button>
              }
            </div>
          }
        </div>
      }
      @if (showTheme()) {
        <ng-template #themeTip>
          <div class="space-y-0.5">
            <div class="font-medium">
              {{ isDark() ? i18n.t('topbar.theme.toLight') : i18n.t('topbar.theme.toDark') }}
            </div>
            <div class="text-muted-foreground">
              {{ isDark() ? i18n.t('topbar.theme.currentDark') : i18n.t('topbar.theme.currentLight') }}
            </div>
          </div>
        </ng-template>
        <button
          type="button"
          [class]="iconBtn"
          [sldTooltip]="themeTip"
          [attr.aria-label]="isDark() ? i18n.t('topbar.theme.toLight') : i18n.t('topbar.theme.toDark')"
          [attr.aria-pressed]="isDark()"
          (click)="toggleTheme()"
        >
          <svg [sldIcon]="isDark() ? Sun : Moon"></svg>
        </button>
      }
    </div>
  `,
})
export class SldTopBar {
  protected readonly ctx = inject(SldEditorContext);
  protected readonly i18n = inject(SldI18n);
  protected readonly menu = createPopover<'lang'>();

  protected readonly iconBtn = buttonVariants('ghost', 'icon');
  protected readonly Sun = Sun;
  protected readonly Moon = Moon;
  protected readonly Languages = Languages;
  protected readonly Check = Check;

  private readonly readOnly = select((s) => s.readOnly);
  protected readonly title = computed(() => this.ctx.config().title);
  protected readonly showFile = computed(() => !this.readOnly() && this.ctx.feature('fileMenu'));
  protected readonly showExport = computed(() => this.ctx.feature('exportMenu'));
  protected readonly showTheme = computed(() => this.ctx.feature('themeToggle'));

  // ------------------------------------------------------------- theme
  protected readonly isDark = computed(() => this.ctx.theme() === 'dark');

  protected toggleTheme(): void {
    const next = this.isDark() ? 'light' : 'dark';
    this.ctx.theme.set(next);
    persistTheme(next);
  }

  // ---------------------------------------------------------- language
  protected readonly locale = this.i18n.locale;
  protected readonly locales = computed(() => this.ctx.config().locales);
  protected readonly showLocales = computed(
    () => this.ctx.feature('localeSwitcher') && this.locales().length > 1,
  );
  protected readonly names = computed(() => {
    const out: Record<string, string> = {};
    for (const l of this.locales()) out[l] = localeName(l);
    return out;
  });
  /**
   * Exactly English + Chinese configured: the button is the original demo's
   * one-click toggle (LocaleToggle), with its own wording. Any other set gets
   * a menu.
   */
  protected readonly zhEnToggle = computed(() => {
    const l = this.locales();
    return l.length === 2 && l.includes('en') && l.includes('zh');
  });
  protected readonly langLabel = computed(() => {
    if (this.zhEnToggle()) {
      return this.locale() === 'zh'
        ? this.i18n.t('topbar.lang.toEnglish')
        : this.i18n.t('topbar.lang.toChinese');
    }
    return localeName(this.locale());
  });

  /** Anything to show at all. */
  protected readonly visible = computed(
    () =>
      !!this.title() ||
      this.showFile() ||
      this.showExport() ||
      this.showTheme() ||
      this.showLocales(),
  );

  protected onLangClick(): void {
    if (this.zhEnToggle()) {
      this.i18n.setLocale(this.locale() === 'zh' ? 'en' : 'zh');
      return;
    }
    this.menu.toggle('lang');
  }

  protected pickLocale(loc: Locale): void {
    this.menu.close();
    this.i18n.setLocale(loc);
  }
}
