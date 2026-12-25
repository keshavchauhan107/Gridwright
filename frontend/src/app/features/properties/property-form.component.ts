import { ChangeDetectionStrategy, Component, computed, input, output, signal } from '@angular/core';

import type { DeviceProperty, PropertyValue } from '../../core/models';
import { formatProperty, parseSetting, splitProperties } from './property-form';

export interface PropertyChange {
  property: DeviceProperty;
  /** New value; `null` resets the setting to its default. */
  value: PropertyValue;
}

/**
 * A device's equipment properties (docs/sld-document.md §6): the read-only **Nameplate** of its library record
 * and its editable **Settings**. Each settings change is emitted on its own (`changed`); the host sends it as an
 * `update_device` command. Used by the SLD inspector and by the map's properties sheet.
 */
@Component({
  selector: 'app-property-form',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (groups().nameplate.length) {
      <section class="pf-group" data-group="nameplate" aria-label="Nameplate">
        <h5>
          Nameplate
          <span class="lock" title="Read-only: these values come from the equipment library. Pick another library item to change them.">
            <svg viewBox="0 0 24 24" aria-hidden="true"><rect x="5" y="11" width="14" height="9" rx="2" /><path d="M8 11V8a4 4 0 0 1 8 0v3" /></svg>
            from the equipment library
          </span>
        </h5>
        <dl>
          @for (p of groups().nameplate; track p.key) {
            <dt [title]="p.help ?? ''">{{ p.label }}</dt>
            <dd [attr.data-key]="p.key">{{ format(p) }}</dd>
          }
        </dl>
      </section>
    }
    @if (groups().settings.length) {
      <section class="pf-group" data-group="setting" aria-label="Settings">
        <h5>Settings</h5>
        @for (p of groups().settings; track p.key) {
          <div class="pf-row" [attr.data-key]="p.key" [class.changed]="!p.is_default">
            <label class="pf-label" [attr.for]="'pf-' + uid + '-' + p.key" [title]="p.help ?? ''">
              {{ p.label }}
              @if (p.minimum !== null && p.minimum !== undefined || p.maximum !== null && p.maximum !== undefined) {
                <small>{{ range(p) }}</small>
              }
            </label>
            <span class="pf-input">
              @switch (p.type) {
                @case ('boolean') {
                  <input type="checkbox" [id]="'pf-' + uid + '-' + p.key" [checked]="p.value === true"
                    [disabled]="!p.editable || busy()" (change)="commit(p, $any($event.target).checked)" />
                }
                @case ('enum') {
                  <select [id]="'pf-' + uid + '-' + p.key" [disabled]="!p.editable || busy()" (change)="commit(p, $any($event.target).value)">
                    @for (o of p.options ?? []; track o) {
                      <option [value]="o" [selected]="o === p.value">{{ o }}</option>
                    }
                  </select>
                }
                @case ('string') {
                  <input type="text" [id]="'pf-' + uid + '-' + p.key" [value]="p.value ?? ''" [placeholder]="placeholder(p)"
                    [disabled]="!p.editable || busy()" (change)="commit(p, $any($event.target).value)" />
                }
                @default {
                  <input type="number" [id]="'pf-' + uid + '-' + p.key" [value]="p.value ?? ''" [placeholder]="placeholder(p)"
                    [attr.min]="p.minimum ?? null" [attr.max]="p.maximum ?? null" [attr.step]="p.type === 'integer' ? 1 : 'any'"
                    [disabled]="!p.editable || busy()" (change)="commit(p, $any($event.target).value)" />
                }
              }
              @if (p.unit) { <i class="unit">{{ p.unit }}</i> }
              @if (!p.is_default && p.editable) {
                <button type="button" class="reset" [disabled]="busy()" [title]="'Back to the default (' + defaultText(p) + ')'"
                  [attr.aria-label]="'Reset ' + p.label + ' to the default'" (click)="reset(p)">Reset</button>
              }
            </span>
            @if (errors()[p.key]; as e) { <span class="pf-error" role="alert">{{ e }}</span> }
          </div>
        }
      </section>
    }
  `,
  styles: `
    :host { display: block; font-size: var(--pf-font-size, 12.5px); color: var(--pf-text, #1f2a37); }
    .pf-group + .pf-group { margin-top: 12px; }
    h5 { margin: 0 0 6px; font-size: var(--pf-heading-size, 11px); font-weight: 700; letter-spacing: .04em; text-transform: uppercase; color: var(--pf-muted, #5b6472);
      display: flex; align-items: center; gap: 8px; }
    .lock { display: inline-flex; align-items: center; gap: 3px; font-weight: 500; text-transform: none; letter-spacing: 0; font-size: 11px; }
    .lock svg { width: 12px; height: 12px; fill: none; stroke: currentColor; stroke-width: 2; }
    dl { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 3px 10px; margin: 0; }
    dt { color: var(--pf-muted, #5b6472); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    dd { margin: 0; text-align: right; font-variant-numeric: tabular-nums; }
    .pf-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 2px 8px; padding: 3px 0; }
    .pf-label { overflow: hidden; text-overflow: ellipsis; }
    .pf-label small { color: var(--pf-muted, #5b6472); margin-left: 4px; }
    .pf-row.changed .pf-label { font-weight: 600; }
    .pf-input { display: inline-flex; align-items: center; gap: 4px; }
    /* --pf-* let a host restyle the controls (the SLD editor's panel does). */
    input[type='number'], input[type='text'], select { width: var(--pf-input-w, 92px); height: var(--pf-input-h, 26px);
      border: 1px solid var(--pf-input-border, var(--line, #e3e6ea)); border-radius: var(--pf-radius, 6px);
      padding: 0 6px; font: inherit; color: inherit; background: var(--pf-input-bg, #fff); box-sizing: border-box; }
    input:focus, select:focus { outline: var(--pf-focus-outline, 2px solid color-mix(in srgb, var(--brand, #1a8754) 35%, transparent));
      border-color: var(--pf-focus-border, var(--brand, #1a8754)); }
    .unit { font-style: normal; color: var(--pf-muted, #5b6472); min-width: 18px; }
    .reset { border: 0; background: none; color: var(--brand, #1a8754); cursor: pointer; font: inherit; font-size: 11px; padding: 0 2px; }
    .reset:disabled { opacity: .5; cursor: default; }
    .pf-error { grid-column: 1 / -1; color: #c92a2a; font-size: 11px; }
  `,
})
export class PropertyFormComponent {
  readonly properties = input<readonly DeviceProperty[] | null | undefined>([]);
  readonly busy = input(false);
  readonly changed = output<PropertyChange>();

  private static next = 0;
  protected readonly uid = ++PropertyFormComponent.next;
  protected readonly groups = computed(() => splitProperties(this.properties()));
  protected readonly errors = signal<Record<string, string>>({});

  protected format(p: DeviceProperty): string {
    return formatProperty(p);
  }

  protected range(p: DeviceProperty): string {
    const lo = p.minimum ?? null;
    const hi = p.maximum ?? null;
    if (lo !== null && hi !== null) return `${lo} … ${hi}`;
    return lo !== null ? `≥ ${lo}` : `≤ ${hi}`;
  }

  protected defaultText(p: DeviceProperty): string {
    return p.default === null || p.default === undefined ? 'none' : formatProperty({ ...p, value: p.default });
  }

  protected placeholder(p: DeviceProperty): string {
    return p.default === null || p.default === undefined ? '' : String(p.default);
  }

  protected commit(p: DeviceProperty, raw: string | boolean): void {
    const parsed = parseSetting(p, raw);
    if (!parsed.ok) {
      this.errors.update((e) => ({ ...e, [p.key]: parsed.error }));
      return;
    }
    this.errors.update(({ [p.key]: _gone, ...rest }) => rest);
    if (parsed.value === p.value && !(parsed.value === null && !p.is_default)) return;
    this.changed.emit({ property: p, value: parsed.value });
  }

  protected reset(p: DeviceProperty): void {
    this.errors.update(({ [p.key]: _gone, ...rest }) => rest);
    this.changed.emit({ property: p, value: null });
  }
}
