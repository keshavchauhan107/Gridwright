import { ChangeDetectionStrategy, Component, computed, effect, inject, signal, untracked } from '@angular/core';
import { DomSanitizer, SafeHtml } from '@angular/platform-browser';
import { firstValueFrom } from 'rxjs';

import { ApiService } from '../../core/api.service';
import { EquipmentCatalogue, ratings } from '../../core/equipment-catalogue';
import { CustomerLoad, DeviceDetail, Equipment } from '../../core/models';
import { DEVICE_ICONS, SYMBOLS } from '../../core/symbols';
import { WorkspaceStore } from '../../core/workspace.store';
import { EquipmentPickerComponent } from './equipment-picker.component';
import { PropertyFormComponent, type PropertyChange } from '../properties/property-form.component';
import { settingsCommand, settingsSummary } from '../properties/property-form';

const LABELS: Record<string, string> = {
  cable: 'Cable', overhead_line: 'Overhead line', transformer: 'Distribution transformer', breaker: 'Circuit breaker',
  switch: 'Switch', fuse: 'Fuse', recloser: 'Recloser', sectionalizer: 'Sectionalizer', shunt_capacitor: 'Shunt capacitor',
  regulator: 'Voltage regulator', spot_load: 'Spot load', pv: 'PV system', bess: 'Battery storage (BESS)',
  generator: 'Generator',
};
/** DER (PV, batteries, generators) carry their ratings as attributes (kw, kva, pf, kwh...), not library equipment. */
const DER = new Set(['pv', 'bess', 'generator']);
/** Device types a device can be swapped for in place (same section, same id). */
const FAMILIES = [['breaker', 'switch', 'fuse', 'recloser', 'sectionalizer'], ['cable', 'overhead_line']];
const SWITCHING = new Set(FAMILIES[0]);
const CONDUCTOR = new Set(FAMILIES[1]);
const PHASES = ['A', 'B', 'C', 'AB', 'AC', 'BC', 'ABC', 'NONE'];

interface Draft {
  type: string;
  equipment_id: string | null;
  state: 'open' | 'closed';
  phase: string | null;
  location: 'from' | 'to' | 'body';
  label: string;
  length_m: number | null;
  attributes: { key: string; value: string }[];
  loads: CustomerLoad[];
}

/**
 * Properties of the device selected on the map: rating, equipment from the library, operating state,
 * phases, position, loads and free attributes. Edits are staged and applied as one undoable command batch.
 */
@Component({
  selector: 'app-device-properties',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [EquipmentPickerComponent, PropertyFormComponent],
  templateUrl: './device-properties.component.html',
  styleUrl: './device-properties.component.css',
})
export class DevicePropertiesComponent {
  protected readonly store = inject(WorkspaceStore);
  protected readonly catalogue = inject(EquipmentCatalogue);
  private readonly api = inject(ApiService);
  private readonly sanitizer = inject(DomSanitizer);

  protected readonly detail = signal<DeviceDetail | null>(null);
  protected readonly draft = signal<Draft | null>(null);
  protected readonly busy = signal(false);
  protected readonly error = signal<string | null>(null);
  protected readonly confirmRemove = signal(false);
  protected readonly showAllParams = signal(false);
  protected readonly phases = PHASES;

  protected readonly original = computed(() => {
    const d = this.detail();
    return d ? toDraft(d) : null;
  });
  protected readonly uid = computed(() => {
    const d = this.detail()?.device;
    return d ? `${d.type}:${d.id}` : '';
  });
  protected readonly family = computed(() => FAMILIES.find((f) => f.includes(this.detail()?.device.type ?? '')) ?? null);
  protected readonly switching = computed(() => SWITCHING.has(this.draft()?.type ?? ''));
  protected readonly conductor = computed(() => CONDUCTOR.has(this.draft()?.type ?? ''));
  /** Library catalogue of the drafted type (spot loads have none). */
  protected readonly equipmentType = computed(() => {
    const type = this.draft()?.type;
    if (!type || type === 'spot_load' || DER.has(type)) return null;
    return type === this.detail()?.device.type ? this.detail()?.equipment_type ?? type : type;
  });
  protected readonly options = computed(() => this.catalogue.list(this.equipmentType()));
  protected readonly equipment = computed<Equipment | null>(() => {
    const id = this.draft()?.equipment_id;
    if (!id) return null;
    return this.options().find((e) => e.id === id) ?? (this.detail()?.equipment?.id === id ? this.detail()!.equipment : null);
  });
  protected readonly params = computed(() => Object.entries(this.equipment()?.params ?? {}).filter(([, v]) => v !== '' && v !== null));
  protected readonly findings = computed(() => this.store.findings().filter((f) => f.element_ids.includes(this.uid())));
  protected readonly changes = computed(() => {
    const a = this.original();
    const b = this.draft();
    if (!a || !b) return [] as string[];
    const out: string[] = [];
    if (a.type !== b.type) out.push('type');
    for (const k of ['equipment_id', 'state', 'phase', 'location', 'label', 'length_m'] as const) {
      if ((a[k] ?? null) !== (b[k] ?? null) && !(k === 'label' && !a[k] && !b[k])) out.push(k);
    }
    if (JSON.stringify(a.attributes) !== JSON.stringify(b.attributes.filter((r) => r.key.trim()))) out.push('attributes');
    if (JSON.stringify(a.loads) !== JSON.stringify(b.loads)) out.push('loads');
    return out;
  });
  protected readonly totalKva = computed(() => (this.draft()?.loads ?? []).reduce((sum, l) => sum + (+l.kva || 0), 0));

  constructor() {
    // Reload whenever the selection changes or the feeder is redrawn (edits, undo, agent changes).
    effect(() => {
      const sel = this.store.selected();
      const feeder = this.store.activeFeeder();
      this.store.activeGeojson();
      this.store.networkVersion();
      untracked(() => void this.load(sel, feeder));
    });
    effect(() => {
      const type = this.equipmentType();
      if (type) void this.catalogue.load(type);
    });
  }

  private async load(sel: { type: string; id: string } | null, feeder: string | null): Promise<void> {
    if (!sel || !feeder) {
      this.detail.set(null);
      this.draft.set(null);
      return;
    }
    const same = this.detail()?.device.type === sel.type && this.detail()?.device.id === sel.id;
    try {
      const detail = await firstValueFrom(this.api.device(feeder, sel.type, sel.id));
      if (this.store.selected() !== sel) return; // a newer selection won
      const keepDraft = same && this.changes().length > 0 && !this.busy();
      this.detail.set(detail);
      if (!keepDraft) this.draft.set(toDraft(detail));
      this.error.set(null);
      if (!same) {
        this.confirmRemove.set(false);
        this.showAllParams.set(false);
      }
    } catch {
      if (this.store.selected() === sel) this.close(); // removed (e.g. by undo)
    }
  }

  close(): void {
    this.store.selected.set(null);
  }

  /** A nameplate/settings change (docs/sld-document.md §6): one `update_device settings` command, applied at once. */
  protected async setSetting(change: PropertyChange): Promise<void> {
    const dev = this.detail()?.device;
    if (!dev) return;
    this.busy.set(true);
    const ok = await this.store.applyCommands([settingsCommand(dev.type, dev.id, { [change.property.key]: change.value })],
      settingsSummary(change.property, change.value, dev.id));
    this.busy.set(false);
    if (ok) await this.load(this.store.selected(), this.store.activeFeeder());
  }

  protected patch(change: Partial<Draft>): void {
    this.draft.update((d) => (d ? { ...d, ...change } : d));
  }

  protected setState(state: 'open' | 'closed'): void {
    const d = this.draft()!;
    const sectionPhase = this.detail()?.section?.phase ?? 'ABC';
    // An open switch carries no phases (like the open tie point the tools place); closing restores the section's.
    const phase = state === 'open' ? 'NONE' : d.phase === 'NONE' ? sectionPhase : d.phase;
    this.patch({ state, phase });
  }

  protected setType(type: string): void {
    const d = this.draft()!;
    if (type === d.type) return;
    const original = this.original()!;
    const typical = this.store.meta()?.typical_equipment ?? {};
    this.patch({ type, equipment_id: type === original.type ? original.equipment_id : null });
    void this.catalogue.load(type).then((items) => {
      if (this.draft()?.type !== type || this.draft()?.equipment_id) return;
      const known = new Set(Object.values(typical));
      const pick = items.find((e) => known.has(e.id)) ?? items[0];
      if (pick) this.patch({ equipment_id: pick.id });
    });
  }

  protected setLoad(index: number, change: Partial<CustomerLoad>): void {
    this.draft.update((d) => (d ? { ...d, loads: d.loads.map((l, i) => (i === index ? { ...l, ...change } : l)) } : d));
  }

  protected addLoad(): void {
    const d = this.draft()!;
    const id = this.detail()!.device.id;
    let n = d.loads.length + 1;
    while (d.loads.some((l) => l.customer_id === `${id}-C${n}`)) n++;
    this.patch({ loads: [...d.loads, { device_id: id, customer_id: `${id}-C${n}`, consumer_class: 'Domestic', kva: 5, power_factor_pct: 95, phase: 'ABC' }] });
  }

  protected removeLoad(index: number): void {
    this.patch({ loads: this.draft()!.loads.filter((_, i) => i !== index) });
  }

  protected setAttr(index: number, change: Partial<{ key: string; value: string }>): void {
    this.draft.update((d) => (d ? { ...d, attributes: d.attributes.map((a, i) => (i === index ? { ...a, ...change } : a)) } : d));
  }

  protected addAttr(): void {
    this.patch({ attributes: [...this.draft()!.attributes, { key: '', value: '' }] });
  }

  protected removeAttr(index: number): void {
    this.patch({ attributes: this.draft()!.attributes.filter((_, i) => i !== index) });
  }

  protected revert(): void {
    const d = this.detail();
    if (d) this.draft.set(toDraft(d));
    this.error.set(null);
  }

  protected openSibling(type: string, id: string): void {
    this.store.selected.set({ type, id });
  }

  protected async apply(): Promise<void> {
    const detail = this.detail();
    const draft = this.draft();
    const original = this.original();
    if (!detail || !draft || !original || !this.changes().length) return;
    const bad = draft.loads.find((l) => !(+l.kva >= 0) || !(+l.power_factor_pct >= 0 && +l.power_factor_pct <= 100));
    if (bad) return this.error.set(`Check the kVA and power factor of ${bad.customer_id}`);
    if (draft.length_m !== null && !(draft.length_m >= 0)) return this.error.set('Length must be zero or more');

    const dev = detail.device;
    const attributes = attrObject(draft.attributes, dev.attributes);
    const commands: Record<string, unknown>[] = [];
    if (draft.type !== dev.type) {
      commands.push(
        { op: 'remove_device', type: dev.type, id: dev.id },
        { op: 'add_device', device: { ...dev, type: draft.type, equipment_id: draft.equipment_id, state: draft.state, phase: draft.phase,
          location: draft.location, label: draft.label.trim() || null, length_m: draft.length_m, attributes } },
      );
    } else {
      const update: Record<string, unknown> = { op: 'update_device', type: dev.type, id: dev.id };
      const changed = new Set(this.changes());
      if (changed.has('equipment_id')) update['equipment_id'] = draft.equipment_id;
      if (changed.has('state')) update['state'] = draft.state;
      if (changed.has('phase')) update['phase'] = draft.phase;
      if (changed.has('location')) update['location'] = draft.location;
      if (changed.has('label')) update['label'] = draft.label.trim() || null;
      if (changed.has('length_m')) update['length_m'] = draft.length_m;
      if (changed.has('attributes')) update['attributes'] = attributes;
      if (Object.keys(update).length > 3) commands.push(update);
    }
    const before = new Map(original.loads.map((l) => [l.customer_id, JSON.stringify(l)]));
    const after = new Map(draft.loads.map((l) => [l.customer_id, l]));
    for (const [customer, json] of before) {
      const next = after.get(customer);
      if (!next || JSON.stringify(next) !== json) commands.push({ op: 'remove_load', device_id: dev.id, customer_id: customer });
    }
    for (const load of draft.loads) {
      if (before.get(load.customer_id) !== JSON.stringify(load)) {
        commands.push({ op: 'add_load', load: { ...load, kva: +load.kva, power_factor_pct: +load.power_factor_pct } });
      }
    }

    this.busy.set(true);
    this.error.set(null);
    const name = `${LABELS[draft.type] ?? draft.type} ${dev.id}`;
    const ok = await this.store.applyCommands(commands, `Updated ${name}`);
    this.busy.set(false);
    if (ok && draft.type !== dev.type) this.store.selected.set({ type: draft.type, id: dev.id });
    else if (ok) await this.load(this.store.selected(), this.store.activeFeeder());
  }

  protected async remove(): Promise<void> {
    const dev = this.detail()?.device;
    if (!dev) return;
    this.busy.set(true);
    const label = LABELS[dev.type] ?? dev.type;
    const ok = CONDUCTOR.has(dev.type)
      ? await this.store.applyCommands([{ op: 'remove_section', id: dev.section_id }], `Removed section ${dev.section_id} and its devices`)
      : await this.store.applyCommands([{ op: 'remove_device', type: dev.type, id: dev.id }], `Removed ${label} ${dev.id}`);
    this.busy.set(false);
    if (ok) this.close();
  }

  // ------------------------------------------------------------------ view helpers
  protected label(type: string): string {
    return LABELS[type] ?? type.replace(/_/g, ' ');
  }

  protected rate(e: Equipment): string[] {
    return ratings(e);
  }

  protected param(key: string): string {
    return key.replace(/_/g, ' ');
  }

  protected icon(type: string): SafeHtml {
    return this.sanitizer.bypassSecurityTrustHtml(SYMBOLS[DEVICE_ICONS[type] ?? 'node'] ?? SYMBOLS['node']); // static markup from symbols.ts
  }

  protected num(value: string): number | null {
    return value === '' ? null : Number(value);
  }
}

function toDraft(d: DeviceDetail): Draft {
  const dev = d.device;
  return {
    type: dev.type,
    equipment_id: dev.equipment_id,
    state: dev.state,
    phase: dev.phase,
    location: dev.location,
    label: dev.label ?? '',
    length_m: dev.length_m,
    attributes: Object.entries(dev.attributes ?? {}).map(([key, value]) => ({ key, value: typeof value === 'string' ? value : JSON.stringify(value) })),
    loads: d.loads.map((l) => ({ ...l })),
  };
}

/** Attribute rows back to an object; values that were not strings are parsed back (numbers, booleans, JSON). */
function attrObject(rows: { key: string; value: string }[], before: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const { key, value } of rows) {
    const k = key.trim();
    if (!k) continue;
    if (typeof before[k] === 'string' || before[k] === undefined && !/^(-?\d+(\.\d+)?|true|false|null|[[{].*)$/s.test(value)) {
      out[k] = value;
      continue;
    }
    try {
      out[k] = JSON.parse(value);
    } catch {
      out[k] = value;
    }
  }
  return out;
}
