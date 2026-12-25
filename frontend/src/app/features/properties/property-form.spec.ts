import { TestBed } from '@angular/core/testing';
import { describe, expect, it } from 'vitest';

import type { DeviceProperty } from '../../core/models';
import { PropertyFormComponent, type PropertyChange } from './property-form.component';
import { formatProperty, parseSetting, settingsCommand, settingsSummary, splitProperties } from './property-form';

const P = (over: Partial<DeviceProperty>): DeviceProperty => ({
  key: 'k', label: 'K', group: 'setting', type: 'number', unit: null, value: null, editable: true, is_default: true, default: null,
  minimum: null, maximum: null, options: null, help: null, ...over,
});

const PROPS: DeviceProperty[] = [
  P({ key: 'rated_kva', label: 'Rated power', group: 'nameplate', type: 'number', unit: 'kVA', value: 250, editable: false }),
  P({ key: 'vector_group', label: 'Vector group', group: 'nameplate', type: 'string', value: 'Dyn11', editable: false }),
  P({ key: 'tap_count', label: 'Tap count', type: 'integer', value: 5, default: 5, minimum: 1, maximum: 33 }),
  P({ key: 'tap_position', label: 'Tap position', type: 'integer', value: 1, default: 0, minimum: -2, maximum: 2, is_default: false }),
  P({ key: 'tap_side', label: 'Tap side', type: 'enum', value: 'primary', default: 'primary', options: ['primary', 'secondary'] }),
  P({ key: 'reclose_enabled', label: 'Reclose', type: 'boolean', value: false, default: false }),
];

describe('property form helpers', () => {
  it('splits nameplate and settings', () => {
    const { nameplate, settings } = splitProperties(PROPS);
    expect(nameplate.map((p) => p.key)).toEqual(['rated_kva', 'vector_group']);
    expect(settings.map((p) => p.key)).toEqual(['tap_count', 'tap_position', 'tap_side', 'reclose_enabled']);
    expect(splitProperties(undefined)).toEqual({ nameplate: [], settings: [] });
  });

  it('formats values with units', () => {
    expect(formatProperty(PROPS[0])).toBe('250 kVA');
    expect(formatProperty(P({ type: 'boolean', value: true }))).toBe('Yes');
    expect(formatProperty(P({ value: null }))).toBe('—');
    expect(formatProperty(P({ value: 0.1 + 0.2 }))).toBe('0.3');
  });

  it('parses settings within the registry limits', () => {
    const tap = PROPS[3];
    expect(parseSetting(tap, '2')).toEqual({ ok: true, value: 2 });
    expect(parseSetting(tap, '')).toEqual({ ok: true, value: null });
    expect(parseSetting(tap, '3')).toEqual({ ok: false, error: 'At most 2' });
    expect(parseSetting(tap, '-3')).toEqual({ ok: false, error: 'At least -2' });
    expect(parseSetting(tap, '1.5')).toEqual({ ok: false, error: 'Enter a whole number' });
    expect(parseSetting(tap, 'x')).toEqual({ ok: false, error: 'Enter a number' });
    expect(parseSetting(PROPS[4], 'secondary')).toEqual({ ok: true, value: 'secondary' });
    expect(parseSetting(PROPS[4], 'middle').ok).toBe(false);
    expect(parseSetting(PROPS[5], true)).toEqual({ ok: true, value: true });
  });

  it('builds the update_device settings command', () => {
    expect(settingsCommand('transformer', 'DT1', { tap_position: null })).toEqual({
      op: 'update_device', type: 'transformer', id: 'DT1', settings: { tap_position: null },
    });
    expect(settingsSummary(PROPS[3], null, 'DT1')).toBe('Reset tap position of DT1 to the default');
    expect(settingsSummary(PROPS[2], 7, 'DT1')).toBe('Set tap count of DT1 to 7');
  });
});

describe('PropertyFormComponent', () => {
  function render(props = PROPS) {
    const fixture = TestBed.createComponent(PropertyFormComponent);
    fixture.componentRef.setInput('properties', props);
    const changes: PropertyChange[] = [];
    fixture.componentInstance.changed.subscribe((c) => changes.push(c));
    fixture.detectChanges();
    return { fixture, el: fixture.nativeElement as HTMLElement, changes };
  }

  it('shows the nameplate read-only, from the equipment library', () => {
    const { el } = render();
    const plate = el.querySelector('[data-group="nameplate"]')!;
    expect(plate.textContent).toContain('from the equipment library');
    expect(plate.querySelector('dd[data-key="rated_kva"]')!.textContent).toBe('250 kVA');
    expect(plate.querySelector('dd[data-key="vector_group"]')!.textContent).toBe('Dyn11');
    expect(plate.querySelectorAll('input, select, button').length).toBe(0);
  });

  it('makes settings editable and emits one change per field', () => {
    const { el, changes, fixture } = render();
    const settings = el.querySelector('[data-group="setting"]')!;
    expect(settings.querySelectorAll('input, select').length).toBe(4);
    const count = settings.querySelector<HTMLInputElement>('[data-key="tap_count"] input')!;
    count.value = '7';
    count.dispatchEvent(new Event('change'));
    const side = settings.querySelector<HTMLSelectElement>('[data-key="tap_side"] select')!;
    side.value = 'secondary';
    side.dispatchEvent(new Event('change'));
    const reclose = settings.querySelector<HTMLInputElement>('[data-key="reclose_enabled"] input')!;
    reclose.checked = true;
    reclose.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    expect(changes.map((c) => [c.property.key, c.value])).toEqual([['tap_count', 7], ['tap_side', 'secondary'], ['reclose_enabled', true]]);
  });

  it('rejects out-of-range values without emitting', () => {
    const { el, changes, fixture } = render();
    const pos = el.querySelector<HTMLInputElement>('[data-key="tap_position"] input')!;
    pos.value = '9';
    pos.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    expect(changes).toEqual([]);
    expect(el.querySelector('[data-key="tap_position"] .pf-error')!.textContent).toBe('At most 2');
  });

  it('offers reset only for settings away from their default, and resets to null', () => {
    const { el, changes } = render();
    expect(el.querySelector('[data-key="tap_count"] .reset')).toBeNull();
    const reset = el.querySelector<HTMLButtonElement>('[data-key="tap_position"] .reset')!;
    expect(reset.title).toBe('Back to the default (0)');
    reset.click();
    expect(changes.map((c) => [c.property.key, c.value])).toEqual([['tap_position', null]]);
  });

  it('disables settings that are not editable and while busy', () => {
    const { el, fixture } = render([P({ key: 'pickup_a', label: 'Pickup', value: 100, editable: false })]);
    expect(el.querySelector<HTMLInputElement>('[data-key="pickup_a"] input')!.disabled).toBe(true);
    fixture.componentRef.setInput('properties', [P({ key: 'pickup_a', label: 'Pickup', value: 100 })]);
    fixture.componentRef.setInput('busy', true);
    fixture.detectChanges();
    expect(el.querySelector<HTMLInputElement>('[data-key="pickup_a"] input')!.disabled).toBe(true);
  });
});
