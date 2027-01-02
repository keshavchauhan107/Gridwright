import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { API } from '../../core/api.service';
import { ElementRef } from './engine/glb';
import { Vec3 } from './engine/matrix';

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

/** Something that was found in a capture and in the network or on the map. */
export interface Match {
  /** In the capture: metres east, north and up from its origin. */
  at: Vec3;
  lon: number;
  lat: number;
  name: string;
  /** How far the capture is off there; the service says it. */
  error_m?: number;
  /** How far it would be off if only the other points were used; from four points on. */
  without_it_m?: number;
}
/** Where a capture lies. `by`: from matched points, from the positions of its photos, or only roughly, by hand. */
export interface Placement {
  lon: number;
  lat: number;
  height: number;
  turn: number;
  scale: number;
  by: 'points' | 'photos' | 'hand';
  points: Match[];
  rms_m?: number;
  worst_m?: number;
  /** With fewer points the errors say nothing about the place. */
  enough_points?: boolean;
}
/** A place that was photographed from all sides, as Gaussian splats (gridwright-3d/docs/captures.md). */
export interface CaptureInfo {
  id: string;
  status: 'queued' | 'preparing' | 'done' | 'failed';
  /** While it is prepared: what is being done, and which part of the work is done. */
  step?: string | null;
  progress?: number;
  error?: { error: string; message: string } | null;
  name: string;
  credit?: string;
  licence?: string;
  source_url?: string;
  /** The ground it covers: a convex outline, metres from its origin. */
  area?: [number, number][];
  placement?: Placement | null;
  bounds?: [number, number, number, number];
  /** Its outline on the map, closed. */
  on_map?: [number, number][];
}
/** What is known about a file with splats. `georeferenced`: `lon` and `lat` are the place of its origin, and its axes
 *  look east, north and up; otherwise it is put there with its middle, for the time being. */
export interface NewCapture {
  name: string;
  credit: string;
  lon: number;
  lat: number;
  georeferenced: boolean;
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

  // ------------------------------------------------------------------ captures
  captures(): Promise<CaptureInfo[]> {
    return this.json<CaptureInfo[]>('/captures');
  }

  capture(id: string): Promise<CaptureInfo> {
    return this.json<CaptureInfo>(`/captures/${id}`);
  }

  async captureFile(id: string, name: string, signal: AbortSignal): Promise<ArrayBuffer> {
    return (await this.fetch(`/captures/${id}/${name}`, signal)).arrayBuffer();
  }

  /** Sends a file with splats. `onSent` is told which part of it has arrived. */
  async addCapture(file: Blob, about: NewCapture, onSent: (share: number) => void, signal: AbortSignal): Promise<CaptureInfo> {
    await this.json(`/captures/room?bytes=${file.size}`, signal); // says that a file is too large before it is sent
    const answer = await new Promise<Response>((done, fail) => {
      const request = new XMLHttpRequest(); // `fetch` does not tell how much has been sent
      request.open('POST', `${API}/captures?${new URLSearchParams(Object.entries(about).map(([k, v]) => [k, String(v)]))}`);
      request.upload.onprogress = (e) => onSent(e.loaded / e.total);
      request.onload = () => done(new Response(request.responseText, { status: request.status }));
      request.onerror = request.onabort = () => fail(new Error('The file could not be sent'));
      signal.addEventListener('abort', () => request.abort());
      request.send(file);
    });
    return (await checked(answer)).json() as Promise<CaptureInfo>;
  }

  /** Puts a capture where the points say, or its middle at a place. Without `save` it is only told how it would be. */
  placeCapture(id: string, where: { points: Match[] } | { lon: number; lat: number }, save: boolean): Promise<CaptureInfo> {
    return this.json<CaptureInfo>(`/captures/${id}/placement?save=${save}`, undefined, where, 'PUT');
  }

  async deleteCapture(id: string): Promise<void> {
    await this.fetch(`/captures/${id}`, undefined, undefined, 'DELETE');
  }

  private async json<T>(url: string, signal?: AbortSignal, body?: unknown, method?: string): Promise<T> {
    return (await this.fetch(url, signal, body, method)).json() as Promise<T>;
  }

  private async fetch(url: string, signal?: AbortSignal, body?: unknown, method = body ? 'POST' : 'GET'): Promise<Response> {
    const content = body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
    return checked(await fetch(API + url, { method, signal, ...content }));
  }
}

async function checked(answer: Response): Promise<Response> {
  if (answer.ok) return answer;
  const problem = (await answer.json().catch(() => null)) as { detail?: string } | null;
  throw new Error(typeof problem?.detail === 'string' ? problem.detail : `The 3D view could not be loaded (${answer.status})`);
}
