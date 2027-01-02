/** The photographed places there are, which of them are shown, and the one whose place is being found. */
import { Injectable, computed, inject, signal } from '@angular/core';

import type { CaptureOnMap, Met } from './engine/capture-layer';
import { CaptureInfo, Match, NewCapture, Placement, SceneApi } from './scene-api';

/** A capture whose place is being found: the same things are clicked in it and in the model of the network. */
export interface Placing {
  capture: CaptureInfo;
  points: Match[];
  /** What was clicked in the photographs, until the same thing is clicked in the model. */
  seen: Met | null;
  /** Where the capture is with these points. */
  placement: Placement;
}

const POLL = 1500; // milliseconds between questions about a capture that is being prepared
const FAINT = 0.35; // of the photographs while something is to be clicked in the model

/** A place that was written as latitude, longitude, as a map writes it. Null if it is none. */
export function placeIn(text: string): [lon: number, lat: number] | null {
  const [lat, lon, ...more] = text.split(/[\s,;°]+/).filter(Boolean).map(Number);
  return !more.length && Math.abs(lat) <= 85 && Math.abs(lon) <= 180 ? [lon, lat] : null;
}

/** Who made a capture, without the addresses in the text, which are the link then. Null if nobody is named. */
export function creditOf({ credit, source_url }: CaptureInfo): { text: string; url: string } | null {
  if (!credit) return null;
  const address = /https?:\/\/[^\s"<>]*[^\s"<>.,;)]/g;
  const url = credit.match(address)?.[0] ?? (/^https?:/.test(source_url ?? '') ? source_url! : '');
  return { text: credit.replace(address, '').replace(/\s+([.,;)])/g, '$1').replace(/\.{2,}/g, '.').replace(/\s+/g, ' ').trim(), url };
}

/** How far a capture is off at a point, by the place that the other points give it. It tells more than how well the
 * point fits a place that was found with it: one that was matched wrongly pulls the capture towards itself. */
export const offAt = (m: Match): number => m.without_it_m ?? m.error_m ?? 0;

const waits = (c: CaptureInfo) => c.status === 'queued' || c.status === 'preparing';
const textOf = (error: unknown) => (error instanceof Error ? error.message : 'The 3D service gave no answer');

@Injectable({ providedIn: 'root' })
export class Captures {
  private readonly api = inject(SceneApi);
  private readonly followed = new Set<string>();
  private upload = new AbortController();

  readonly all = signal<CaptureInfo[]>([]);
  readonly hidden = signal<ReadonlySet<string>>(new Set());
  /** How much of the photographs is seen, 0 to 1, when none is being placed. */
  readonly opacity = signal(1);
  /** The file that is on its way to the service, and which part of it has arrived. */
  readonly sending = signal<{ name: string; share: number } | null>(null);
  readonly placing = signal<Placing | null>(null);
  readonly problem = signal('');

  readonly shown = computed(() => this.all().filter((c) => c.status === 'done' && c.placement && !this.hidden().has(c.id)));
  /** What the map draws: while a capture is being placed only this one, where it would be. */
  readonly drawn = computed(() => {
    const placing = this.placing();
    return placing ? [onMap(placing.capture, placing.placement)] : this.shown().map((c) => onMap(c, c.placement!));
  });
  readonly strength = computed(() => (this.placing() ? (this.placing()!.seen ? FAINT : 1) : this.opacity()));
  /** Changes when the ground does that they give to the elevation model, also when they are hidden. */
  readonly ground = computed(() => this.all().flatMap(({ id, placement: p }) => (p ? `${id} ${p.lon} ${p.lat} ${p.turn} ${p.scale}` : [])).join());

  async load(): Promise<void> {
    await this.attempt(async () => {
      this.all.set(sorted(await this.api.captures()));
      for (const c of this.all().filter(waits)) void this.follow(c.id);
    });
  }

  toggle(id: string): void {
    this.hidden.update((hidden) => new Set(hidden.has(id) ? [...hidden].filter((h) => h !== id) : [...hidden, id]));
  }

  /** Sends a file; the capture is prepared after that. Goes on when the view is closed. */
  async add(file: File, about: NewCapture): Promise<void> {
    const { signal } = (this.upload = new AbortController());
    const sent = (share: number) => this.sending.set({ name: about.name, share });
    sent(0);
    await this.attempt(async () => {
      const capture = await this.api.addCapture(file, about, sent, signal);
      this.put(capture);
      void this.follow(capture.id);
    });
    if (signal.aborted) this.problem.set('');
    this.sending.set(null);
  }

  stopSending(): void {
    this.upload.abort();
  }

  async delete(id: string): Promise<void> {
    await this.attempt(async () => {
      await this.api.deleteCapture(id);
      this.all.update((all) => all.filter((c) => c.id !== id));
    });
  }

  // ------------------------------------------------------------------ placing
  /** Begins to look for the place of a capture. One without any lies at `centre` meanwhile. */
  async place(capture: CaptureInfo, centre: [number, number]): Promise<void> {
    await this.attempt(async () => {
      const [lon, lat] = centre;
      const placement = capture.placement ?? (await this.api.placeCapture(capture.id, { lon, lat }, false)).placement!;
      this.placing.set({ capture, points: placement.points, seen: null, placement });
    });
  }

  /** Something was clicked in the photographs, or is to be clicked again. */
  look(seen: Met | null): void {
    this.placing.update((p) => p && { ...p, seen });
  }

  /** The same thing was found in the model or on the map. */
  match(place: Omit<Match, 'at'>): Promise<void> {
    const { points, seen } = this.placing()!;
    return this.fit([...points, { at: seen!.at, ...place }]);
  }

  withoutPoint(index: number): Promise<void> {
    return this.fit(this.placing()!.points.filter((_, i) => i !== index));
  }

  save(): Promise<void> {
    const { capture, points } = this.placing()!;
    return this.attempt(async () => {
      this.put(await this.api.placeCapture(capture.id, { points: points.map(plain) }, true));
      this.placing.set(null);
    });
  }

  /** Where the capture lies with some points, and how far it is off at each. */
  private async fit(points: Match[]): Promise<void> {
    this.placing.update((p) => p && { ...p, points, seen: null });
    if (!points.length) return;
    await this.attempt(async () => {
      const { placement } = await this.api.placeCapture(this.placing()!.capture.id, { points: points.map(plain) }, false);
      this.placing.update((p) => (p?.points === points ? { ...p, points: placement!.points, placement: placement! } : p));
    });
  }

  // ------------------------------------------------------------------
  private put(capture: CaptureInfo): void {
    this.all.update((all) => sorted([...all.filter((c) => c.id !== capture.id), capture]));
  }

  private async follow(id: string): Promise<void> {
    if (this.followed.has(id)) return;
    this.followed.add(id);
    try {
      for (let c = await this.api.capture(id); ; c = await this.api.capture(id)) {
        this.put(c);
        if (!waits(c)) return;
        await new Promise((done) => setTimeout(done, POLL));
      }
    } catch {
      // deleted meanwhile, or the service was stopped: the list tells when it is read again
    } finally {
      this.followed.delete(id);
    }
  }

  private async attempt(work: () => Promise<void>): Promise<void> {
    this.problem.set('');
    try {
      await work();
    } catch (error) {
      this.problem.set(textOf(error));
    }
  }
}

const sorted = (all: CaptureInfo[]) => all.sort((a, b) => a.name.localeCompare(b.name));
/** Without what the service has said about it. */
const plain = ({ at, lon, lat, name }: Match): Match => ({ at, lon, lat, name });
const onMap = ({ id, area }: CaptureInfo, { lon, lat, height, turn, scale }: Placement): CaptureOnMap =>
  ({ id, origin: [lon, lat, height], turn, scale, area: area ?? [] });
