import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { API } from '../../core/api.service';
import { ElementRef } from './engine/glb';

/** A scene of the 3D service (gridwright-3d/docs/api.md). */
export interface SceneInfo {
  id: string;
  status: 'queued' | 'building' | 'done' | 'failed';
  /** While it is built: the last scene of the same feeders. */
  previous?: string;
  error?: { error: string; message: string };
  bounds?: [number, number, number, number];
  terrain?: boolean;
  counts?: Record<string, number>;
  /** What the data has and the scene does not show, with numbers. */
  not_drawn?: Record<string, number>;
}

/** A rule that filled a gap in the data. */
export interface Assumption {
  rule: string;
  text: string;
  source: { title?: string; url?: string } | null;
  elements?: number;
  by_kind?: Record<string, number>;
}

export interface PlacedElement extends ElementRef {
  lonlat: [number, number];
  height_m: number;
}
export interface ElementDetail extends PlacedElement {
  facts: Record<string, unknown>;
  derived: Assumption[];
}
/** A conductor that is too close to the ground or to a building when it is hottest. The texts say it in words. */
export interface Clearance {
  rule: string;
  element: ElementRef;
  voltage: string;
  span: string;
  text: string;
  /** Why it may be no finding. */
  doubts: string[];
  suggestions?: { text: string }[];
  lonlat: [number, number];
  span_m: number;
  /** From the first pole to the second, clockwise from north. */
  direction_deg: number;
  distance_m: number;
  required_m: number;
  /** Of the building, if it is about one. */
  building_height_m?: number;
}
export interface ClearanceReport {
  /** Spans by voltage level. */
  checked: Record<string, number>;
  rules: { rule: string; text: string; findings: number; doubtful: number; worst_m: number }[];
  total: number;
  findings: Clearance[];
  surroundings: { used: boolean; missing: number };
  sources: Record<string, { title: string; url: string }>;
  notes: string[];
}
export interface Credit {
  what: string;
  text: string;
  url?: string;
}
export interface Terrain {
  tiles: string[];
  tileSize: number;
  maxzoom: number;
  bounds: [number, number, number, number];
  attribution: string;
}

const path = (id: string) => id.split('/').map(encodeURIComponent).join('/');

@Injectable({ providedIn: 'root' })
export class SceneApi {
  private readonly http = inject(HttpClient);

  /** The scene of some feeders, once it is built. `onBuild` is called when that takes longer than a moment, with the
   *  last scene of the same feeders if there is one. */
  async open(feeders: string[], signal: AbortSignal, onBuild: (previous?: string) => void): Promise<SceneInfo> {
    let scene = await this.json<SceneInfo>('/scenes?wait=1', signal, { feeders });
    while (scene.status === 'queued' || scene.status === 'building') {
      onBuild(scene.previous);
      scene = await this.json<SceneInfo>(`/scenes/${scene.id}?wait=10`, signal);
    }
    if (scene.status === 'failed') throw new Error(scene.error?.message ?? 'The scene could not be built');
    return scene;
  }

  scene(id: string, signal: AbortSignal): Promise<SceneInfo> {
    return this.json<SceneInfo>(`/scenes/${id}`, signal);
  }

  async file(scene: string, name: string, signal: AbortSignal): Promise<ArrayBuffer> {
    return (await this.fetch(`/scenes/${scene}/${name}`, signal)).arrayBuffer();
  }

  /** The elevation model, or null when the 3D service has none. */
  async terrain(signal: AbortSignal): Promise<Terrain | null> {
    const answer = await fetch(`${API}/terrain`, { signal });
    if (answer.status === 404) return null;
    const found = (await checked(answer).then((r) => r.json())) as Terrain;
    // MapLibre loads tiles in a worker, which knows no relative addresses
    return { ...found, tiles: found.tiles.map((t) => location.origin + t) };
  }

  element(scene: string, e: ElementRef): Promise<ElementDetail> {
    const params = e.feeder ? new HttpParams().set('feeder', e.feeder) : undefined;
    return firstValueFrom(this.http.get<ElementDetail>(`${API}/scenes/${scene}/elements/${e.kind}/${path(e.id)}`, { params }));
  }

  assumptions(scene: string): Promise<Assumption[]> {
    return firstValueFrom(this.http.get<Assumption[]>(`${API}/scenes/${scene}/assumptions`));
  }

  derived(scene: string, rule: string, offset: number, limit: number): Promise<{ total: number; elements: PlacedElement[] }> {
    const params = new HttpParams().set('offset', offset).set('limit', limit);
    return firstValueFrom(
      this.http.get<{ total: number; elements: PlacedElement[] }>(`${API}/scenes/${scene}/assumptions/${rule}`, { params }));
  }

  /** The clearance report of a scene, or of one of its feeders, with a part of its findings. The first one takes a while. */
  clearances(scene: string, part: { feeder?: string; rule?: string; offset?: number; limit: number }, signal: AbortSignal): Promise<ClearanceReport> {
    const given = Object.entries(part).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)]);
    return this.json<ClearanceReport>(`/scenes/${scene}/clearances?${new URLSearchParams(given)}`, signal);
  }

  credits(): Promise<Credit[]> {
    return firstValueFrom(this.http.get<Credit[]>(`${API}/scenes/credits`));
  }

  private async json<T>(url: string, signal: AbortSignal, body?: unknown): Promise<T> {
    return (await this.fetch(url, signal, body)).json() as Promise<T>;
  }

  private async fetch(url: string, signal: AbortSignal, body?: unknown): Promise<Response> {
    const init = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
    return checked(await fetch(API + url, { ...init, signal }));
  }
}

async function checked(answer: Response): Promise<Response> {
  if (answer.ok) return answer;
  const problem = (await answer.json().catch(() => null)) as { detail?: string } | null;
  throw new Error(typeof problem?.detail === 'string' ? problem.detail : `The 3D view could not be loaded (${answer.status})`);
}
