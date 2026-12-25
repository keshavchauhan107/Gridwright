// Pure helpers of the equipment properties form (docs/sld-document.md §6): nameplate vs settings, value
// formatting, input parsing with the registry's limits, and the `update_device` command a change sends.
import type { DeviceProperty, PropertyValue } from '../../core/models';

export function splitProperties(props: readonly DeviceProperty[] | null | undefined): {
  nameplate: DeviceProperty[];
  settings: DeviceProperty[];
} {
  const list = props ?? [];
  return { nameplate: list.filter((p) => p.group === 'nameplate'), settings: list.filter((p) => p.group === 'setting') };
}

/** Display text of a value, with its unit ("630 A", "Yes", "—"). */
export function formatProperty(p: Pick<DeviceProperty, 'type' | 'value' | 'unit'>): string {
  const v = p.value;
  if (v === null || v === undefined || v === '') return '—';
  if (p.type === 'boolean' || typeof v === 'boolean') return v ? 'Yes' : 'No';
  const text = typeof v === 'number' ? String(Math.round(v * 1e6) / 1e6) : String(v);
  return p.unit ? `${text} ${p.unit}` : text;
}

export type ParseResult = { ok: true; value: PropertyValue } | { ok: false; error: string };

/**
 * Parse what was typed / picked for a setting. An empty number or text field means "back to the default"
 * (`null`, which the backend removes from the device's settings).
 */
export function parseSetting(p: DeviceProperty, raw: string | boolean): ParseResult {
  switch (p.type) {
    case 'boolean':
      return { ok: true, value: raw === true || raw === 'true' };
    case 'enum': {
      const text = String(raw);
      if (p.options?.length && !p.options.includes(text)) return { ok: false, error: `Choose one of ${p.options.join(', ')}` };
      return { ok: true, value: text };
    }
    case 'string': {
      const text = String(raw).trim();
      return { ok: true, value: text === '' ? null : text };
    }
    case 'number':
    case 'integer': {
      const text = String(raw).trim();
      if (text === '') return { ok: true, value: null };
      const n = Number(text);
      if (!Number.isFinite(n)) return { ok: false, error: 'Enter a number' };
      if (p.type === 'integer' && !Number.isInteger(n)) return { ok: false, error: 'Enter a whole number' };
      if (p.minimum !== null && p.minimum !== undefined && n < p.minimum) return { ok: false, error: `At least ${p.minimum}${p.unit ? ' ' + p.unit : ''}` };
      if (p.maximum !== null && p.maximum !== undefined && n > p.maximum) return { ok: false, error: `At most ${p.maximum}${p.unit ? ' ' + p.unit : ''}` };
      return { ok: true, value: n };
    }
  }
}

/** `update_device` with settings (a `null` value resets that setting to its default). */
export function settingsCommand(type: string, id: string, settings: Record<string, PropertyValue>): Record<string, unknown> {
  return { op: 'update_device', type, id, settings };
}

/** Human summary of a settings change, for the toast and the audit trail. */
export function settingsSummary(p: DeviceProperty, value: PropertyValue, device: string): string {
  if (value === null) return `Reset ${p.label.toLowerCase()} of ${device} to the default`;
  return `Set ${p.label.toLowerCase()} of ${device} to ${formatProperty({ ...p, value })}`;
}
