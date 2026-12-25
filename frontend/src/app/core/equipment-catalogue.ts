import { Injectable, computed, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { ApiService } from './api.service';
import { Equipment } from './models';
import { WorkspaceStore } from './workspace.store';

/** Equipment library items by catalogue type, fetched once and shared by the tools rail and the properties panel. */
@Injectable({ providedIn: 'root' })
export class EquipmentCatalogue {
  private readonly api = inject(ApiService);
  private readonly store = inject(WorkspaceStore);
  private readonly items = signal<Record<string, Equipment[]>>({});
  private readonly pending = new Map<string, Promise<Equipment[]>>();

  /** Ids the utility uses most for some role (meta.typical_equipment); shown with a "Typical" badge. */
  readonly typical = computed(() => new Set(Object.values(this.store.meta()?.typical_equipment ?? {})));

  list(type: string | null | undefined): Equipment[] {
    return type ? (this.items()[type] ?? []) : [];
  }

  loaded(type: string): boolean {
    return type in this.items();
  }

  load(type: string): Promise<Equipment[]> {
    if (this.loaded(type)) return Promise.resolve(this.items()[type]);
    let request = this.pending.get(type);
    if (!request) {
      request = firstValueFrom(this.api.equipment(type))
        .catch(() => [] as Equipment[])
        .then((list) => {
          this.items.update((all) => ({ ...all, [type]: list }));
          this.pending.delete(type);
          return list;
        });
      this.pending.set(type, request);
    }
    return request;
  }
}

/** Key ratings of an item, e.g. ["400 A", "11 kV", "3P"]. */
export function ratings(e: Equipment): string[] {
  const out: string[] = [];
  if (e.rated_kva) out.push(`${e.rated_kva} kVA`);
  if (e.rated_current_a) out.push(`${e.rated_current_a} A`);
  if (e.rated_kv) out.push(`${e.rated_kv} kV`);
  if (e.phases) out.push(`${e.phases}P`);
  return out;
}
