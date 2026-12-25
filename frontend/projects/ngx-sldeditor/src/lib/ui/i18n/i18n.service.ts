/**
 * Angular face of the core i18n store (`useLocale`, zustand/vanilla).
 *
 * `t()` and `lib()` read the `locale` signal, so any template or `computed`
 * that calls them re-evaluates when the language changes — the equivalent of
 * the React original's `useT()` / `useLibT()` hooks.
 */

import { Injectable, signal } from '@angular/core';
import { translate, useLocale, type Locale, type LocaleKey, type TranslateParams } from '../../core/i18n';
import { libTranslator } from '../../core/i18n/library';

@Injectable({ providedIn: 'root' })
export class SldI18n {
  private readonly _locale = signal<Locale>(useLocale.getState().locale);
  /** Current UI language. */
  readonly locale = this._locale.asReadonly();

  constructor() {
    // Root service: lives as long as the app, so the subscription never needs
    // tearing down.
    useLocale.subscribe((s) => this._locale.set(s.locale));
  }

  /** Translate a UI message key (`{name}` placeholders filled from `params`). */
  t(key: LocaleKey | (string & {}), params?: TranslateParams): string {
    return translate(this._locale(), key as LocaleKey, params);
  }

  /** Translate a library string (symbol / category / param names). */
  lib(key: string, fallback?: string): string {
    return libTranslator(this._locale())(key, fallback);
  }

  setLocale(locale: Locale): void {
    useLocale.getState().setLocale(locale);
  }
}
