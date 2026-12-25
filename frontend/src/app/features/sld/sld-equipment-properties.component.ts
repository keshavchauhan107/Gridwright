import { ChangeDetectionStrategy, Component, computed, effect, inject, input, signal, untracked } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import type { Element } from 'ngx-sldeditor';

import { ApiService } from '../../core/api.service';
import { EquipmentCatalogue } from '../../core/equipment-catalogue';
import type { DeviceDetail } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';
import { EquipmentPickerComponent } from '../map/equipment-picker.component';
import { PropertyFormComponent, type PropertyChange } from '../properties/property-form.component';
import { settingsCommand, settingsSummary } from '../properties/property-form';
import { roleOf } from './sld-document';

/** What the SLD view offers the inspector section: save pending drawing edits before a network command. */
export abstract class SldSession {
  abstract flush(): Promise<void>;
}

const LABELS: Record<string, string> = {
  breaker: 'circuit breaker', switch: 'switch', fuse: 'fuse', recloser: 'recloser', sectionalizer: 'sectionalizer',
  regulator: 'voltage regulator', transformer: 'transformer', shunt_capacitor: 'shunt capacitor', spot_load: 'load', pv: 'PV system', bess: 'battery',
  generator: 'generator', source: 'source',
};

/**
 * The SLD editor's inspector section for the selected symbol: the network device it draws, its library
 * equipment (picker), nameplate (read-only) and settings (editable). Symbols without a `ref` are either new
 * devices (created on save) or drawing-only.
 */
@Component({
  selector: 'app-sld-equipment-properties',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [EquipmentPickerComponent, PropertyFormComponent],
  template: `
    @switch (role().role) {
      @case ('new') {
        <p class="note" data-role="new">New {{ label(type()) }}: it becomes a network device when the diagram is saved.</p>
      }
      @case ('drawing') {
        <p class="note" data-role="drawing">Drawing only: this symbol is not part of the network.</p>
      }
      @default {
        <div class="eqp" data-role="device" [attr.data-ref]="element().ref">
          <div class="head">
            <span class="kind">{{ label(type()) }}</span>
            <code>{{ deviceId() }}</code>
          </div>
          @if (error()) {
            <p class="note warn">{{ error() }}</p>
          } @else if (!detail()) {
            <p class="note">Loading properties…</p>
          } @else {
            @if (detail()!.equipment_type; as et) {
              <div class="field">
                <span class="lbl">Library item <small>{{ catalogue.list(et).length }} available</small></span>
                <app-equipment-picker [items]="catalogue.list(et)" [value]="detail()!.device.equipment_id"
                  placeholder="Choose from the library" (valueChange)="setEquipment($event)" />
                @if (detail()!.equipment_missing) { <span class="warn small">Not in the library</span> }
              </div>
            }
            <app-property-form [properties]="detail()!.properties ?? []" [busy]="busy()" (changed)="setSetting($event)" />
            @if (!(detail()!.properties ?? []).length) {
              <p class="note">No equipment properties for this device type.</p>
            }
            @if (role().role === 'device') {
              <button type="button" class="more" (click)="openSheet()">All properties…</button>
            }
          }
        </div>
      }
    }
  `,
  styles: `
    /* Lives in the editor's floating right panel (inside .ole-root): take the
       panel's type scale and tokens — 11px labels, muted-foreground text,
       h-7 inputs with border/60 and bg-background/50, ring on focus. Note
       that inside .ole-root --muted is a background colour, so muted text
       uses --muted-foreground. */
    :host { display: block; font-size: 11px; line-height: 1.375; color: var(--foreground, #171717);
      --brand: var(--primary, #0891b2);
      /* App tokens the picker reads: re-point --muted (a text colour in the
         app, a background inside .ole-root) and --text at the editor's. */
      --muted: var(--muted-foreground, #737373);
      --text: var(--foreground, #171717);
      --pf-text: var(--foreground, #171717);
      --pf-muted: var(--muted-foreground, #737373);
      --line: var(--border, #d4d4d4);
      --pf-font-size: 11px;
      --pf-heading-size: 10px;
      --pf-input-h: 28px;
      --pf-input-w: 88px;
      --pf-radius: calc(var(--radius, 0.5rem) - 2px);
      --pf-input-border: color-mix(in oklab, var(--border, #d4d4d4) 60%, transparent);
      --pf-input-bg: color-mix(in oklab, var(--background, #f5f5f5) 50%, transparent);
      --pf-focus-outline: 1px solid var(--ring, #0891b2);
      --pf-focus-border: var(--border, #d4d4d4); }
    .note { margin: 0; color: var(--muted-foreground, #737373); line-height: 1.375; }
    .warn { color: #b45309; }
    .small { font-size: 10px; }
    .head { display: flex; align-items: baseline; gap: 6px; margin-bottom: 8px; }
    .kind { font-weight: 500; text-transform: capitalize; }
    code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 10px; color: var(--muted-foreground, #737373);
      overflow: hidden; text-overflow: ellipsis; }
    .field { display: grid; gap: 4px; margin-bottom: 10px; }
    .lbl { font-size: 11px; color: var(--muted-foreground, #737373); }
    .lbl small { margin-left: 4px; }
    .more { margin-top: 10px; border: 0; background: none; color: var(--primary, #0891b2); cursor: pointer; font: inherit; font-weight: 500; padding: 0; }
    .more:hover { text-decoration: underline; text-underline-offset: 4px; }
  `,
})
export class SldEquipmentPropertiesComponent {
  readonly element = input.required<Element>();
  readonly feeder = input.required<string>();

  private readonly api = inject(ApiService);
  private readonly store = inject(WorkspaceStore);
  private readonly session = inject(SldSession, { optional: true });
  protected readonly catalogue = inject(EquipmentCatalogue);

  protected readonly role = computed(() => roleOf(this.element()));
  protected readonly type = computed(() => {
    const r = this.role();
    return r.role === 'device' || r.role === 'new' ? r.type : r.role === 'source' ? 'source' : '';
  });
  protected readonly deviceId = computed(() => {
    const r = this.role();
    return r.role === 'device' || r.role === 'source' ? r.id : '';
  });
  protected readonly detail = signal<DeviceDetail | null>(null);
  protected readonly error = signal<string | null>(null);
  protected readonly busy = signal(false);

  constructor() {
    effect(() => {
      const type = this.type();
      const id = this.deviceId();
      const feeder = this.feeder();
      this.store.networkVersion();
      untracked(() => void this.load(feeder, type, id));
    });
    effect(() => {
      const et = this.detail()?.equipment_type;
      if (et) void this.catalogue.load(et);
    });
  }

  private request = 0;

  private async load(feeder: string, type: string, id: string): Promise<void> {
    const request = ++this.request;
    if (!id) {
      this.detail.set(null);
      return;
    }
    if (this.detail()?.device.id !== id) this.detail.set(null);
    try {
      const d = await firstValueFrom(this.api.device(feeder, type, id));
      if (request !== this.request) return;
      this.detail.set(d);
      this.error.set(null);
    } catch {
      if (request !== this.request) return;
      this.error.set(type === 'source' ? 'The source has no editable properties here.' : 'This device is not in the network (yet).');
    }
  }

  protected label(type: string): string {
    return LABELS[type] ?? type.replace(/_/g, ' ');
  }

  protected async setEquipment(equipmentId: string | null): Promise<void> {
    const d = this.detail();
    if (!d || equipmentId === d.device.equipment_id) return;
    await this.run([{ op: 'update_device', type: d.device.type, id: d.device.id, equipment_id: equipmentId }],
      `Set the library item of ${d.device.id} to ${equipmentId ?? 'none'}`);
  }

  protected async setSetting(change: PropertyChange): Promise<void> {
    const d = this.detail();
    if (!d) return;
    await this.run([settingsCommand(d.device.type, d.device.id, { [change.property.key]: change.value })],
      settingsSummary(change.property, change.value, d.device.id));
  }

  private async run(commands: Record<string, unknown>[], summary: string): Promise<void> {
    this.busy.set(true);
    try {
      await this.session?.flush(); // pending drawing edits first, so the network command does not race them
      await this.store.applyCommands(commands, summary);
    } finally {
      this.busy.set(false);
    }
  }

  protected openSheet(): void {
    const r = this.role();
    if (r.role !== 'device') return;
    this.store.selected.set({ type: r.type, id: r.id });
    this.store.fullDeviceSheet.set(true);
    this.store.openDrawer('properties');
  }
}
