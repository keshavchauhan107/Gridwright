import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable } from 'rxjs';

import {
  Attachment,
  ChatEvent,
  DeviceDetail,
  Equipment,
  FeatureCollection,
  Finding,
  Meta,
  Place,
  ScreenContext,
  SketchJob,
  SketchSymbol,
  SketchView,
  SketchAutoComplete,
  PropertyDef,
  SldDocument,
  SldSaveResult,
  SldView,
  Thread,
  ThreadSummary,
  TreeNode,
  View,
  StudyOverlay, StudyRun,
  LlmCallDetail,
  LlmUsage,
  UsagePeriod,
} from './models';

export const API = '/api/v1';

/** Thin typed client for the Gridwright REST API. */
/** A chat slash command: ``/name args`` runs one tool at once, without the AI model. */
export interface SlashCommand {
  name: string;
  usage: string;
  summary: string;
  category: string;
  example: string;
  aliases: string[];
}

@Injectable({ providedIn: 'root' })
export class ApiService {
  private readonly http = inject(HttpClient);

  meta(): Observable<Meta> {
    return this.http.get<Meta>(`${API}/meta`);
  }

  tree(): Observable<TreeNode[]> {
    return this.http.get<TreeNode[]>(`${API}/hierarchy/tree`);
  }

  createHierarchy(level: string, data: Record<string, unknown>): Observable<Record<string, unknown>> {
    return this.http.post<Record<string, unknown>>(`${API}/hierarchy/${level}`, data);
  }

  updateHierarchy(level: string, code: string, changes: Record<string, unknown>): Observable<Record<string, unknown>> {
    return this.http.patch<Record<string, unknown>>(`${API}/hierarchy/${level}/${encodeURIComponent(code)}`, changes);
  }

  /** A .nahb file of the given feeders (with their hierarchy, equipment and single-line diagrams). */
  exportNahb(feeders: string[]): Observable<Blob> {
    const params = new HttpParams().set('feeders', feeders.join(','));
    return this.http.get(`${API}/files/nahb/export`, { params, responseType: 'blob' });
  }

  /** Merge a .nahb file into the workspace. 400 with `details.feeders` when feeders exist: retry with `overwrite`. */
  importNahb(file: Blob, name: string, overwrite = false): Observable<{ feeders: number; diagrams: number; overwritten: string[]; equipment: number }> {
    const form = new FormData();
    form.append('file', file, name);
    const params = new HttpParams().set('overwrite', overwrite);
    return this.http.post<{ feeders: number; diagrams: number; overwritten: string[]; equipment: number }>(`${API}/files/nahb/import`, form, { params });
  }

  geojson(feeder: string, view: View, nodes = true): Observable<FeatureCollection> {
    const params = new HttpParams().set('view', view).set('nodes', nodes);
    return this.http.get<FeatureCollection>(`${API}/feeders/${encodeURIComponent(feeder)}/geojson`, { params });
  }

  /** The feeder's single-line diagram (stored, reconciled with the network). */
  sld(feeder: string): Observable<SldView> {
    return this.http.get<SldView>(`${API}/feeders/${encodeURIComponent(feeder)}/sld`);
  }

  /** Save the diagram; the backend applies what changed to the network (docs/sld-document.md §5). */
  saveSld(feeder: string, diagram: SldDocument, baseRevision: number): Observable<SldSaveResult> {
    return this.http.put<SldSaveResult>(`${API}/feeders/${encodeURIComponent(feeder)}/sld`, { diagram, base_revision: baseRevision });
  }

  sldLayout(feeder: string): Observable<SldView> {
    return this.http.post<SldView>(`${API}/feeders/${encodeURIComponent(feeder)}/sld/layout`, {});
  }

  /** The finished studies of a feeder, newest first. */
  studies(feeder: string): Observable<StudyRun[]> {
    return this.http.get<StudyRun[]>(`${API}/studies`, { params: new HttpParams().set('feeder', feeder) });
  }

  /** The same study on the network as it is now: a new study, its result or `{study_id, status}` while it runs. */
  rerunStudy(id: string): Observable<Record<string, any>> {
    return this.http.post<Record<string, any>>(`${API}/studies/${encodeURIComponent(id)}/rerun`, {});
  }

  /** A Gridwright Study result (proxied by the backend to the study service), with `network_state`. */
  study(id: string): Observable<Record<string, any>> {
    return this.http.get<Record<string, any>>(`${API}/studies/${encodeURIComponent(id)}`);
  }

  studyOverlay(id: string, name: string, level?: number | null): Observable<StudyOverlay> {
    let params = new HttpParams();
    if (level !== null && level !== undefined) params = params.set('level', String(level));
    return this.http.get<StudyOverlay>(`${API}/studies/${encodeURIComponent(id)}/overlays/${encodeURIComponent(name)}`, { params });
  }

  overview(): Observable<FeatureCollection> {
    return this.http.get<FeatureCollection>(`${API}/feeders/overview/geojson`);
  }

  /** The grid above the feeders: high-voltage lines, power transformers and substations. */
  gridOverview(): Observable<FeatureCollection> {
    return this.http.get<FeatureCollection>(`${API}/grid/overview`);
  }

  commands(feeder: string, commands: Record<string, unknown>[], summary = ''): Observable<any> {
    return this.http.post(`${API}/feeders/${encodeURIComponent(feeder)}/commands`, { commands, summary });
  }

  renameFeeder(code: string, name: string): Observable<any> {
    return this.http.patch(`${API}/feeders/${encodeURIComponent(code)}`, { name });
  }

  undo(feeder: string): Observable<any> {
    return this.http.post(`${API}/feeders/${encodeURIComponent(feeder)}/undo`, {});
  }

  validate(feeder: string): Observable<{ findings: Finding[]; counts: Record<string, number> }> {
    return this.http.post<{ findings: Finding[]; counts: Record<string, number> }>(
      `${API}/feeders/${encodeURIComponent(feeder)}/validate`,
      {},
    );
  }

  equipment(type: string): Observable<Equipment[]> {
    return this.http.get<Equipment[]>(`${API}/equipment`, { params: new HttpParams().set('type', type).set('limit', 500) });
  }

  /** The equipment property registry: per equipment type, its nameplate and setting definitions. */
  equipmentProperties(): Observable<Record<string, PropertyDef[]>> {
    return this.http.get<Record<string, PropertyDef[]>>(`${API}/equipment/properties`);
  }

  device(feeder: string, type: string, id: string): Observable<DeviceDetail> {
    return this.http.get<DeviceDetail>(
      `${API}/feeders/${encodeURIComponent(feeder)}/devices/${encodeURIComponent(type)}/${id.split('/').map(encodeURIComponent).join('/')}`,
    );
  }

  searchPlaces(q: string, near?: [number, number]): Observable<Place[]> {
    let params = new HttpParams().set('q', q);
    if (near) params = params.set('lon', near[0]).set('lat', near[1]);
    return this.http.get<Place[]>(`${API}/geo/search`, { params });
  }

  threads(): Observable<ThreadSummary[]> {
    return this.http.get<ThreadSummary[]>(`${API}/chat/threads`);
  }

  thread(id: string): Observable<Thread> {
    return this.http.get<Thread>(`${API}/chat/threads/${id}`);
  }

  deleteThread(id: string): Observable<unknown> {
    return this.http.delete(`${API}/chat/threads/${id}`);
  }

  /** Upload a chat photo; its id is sent with the next message. */
  uploadAttachment(file: Blob, name: string): Observable<Attachment> {
    const form = new FormData();
    form.append('file', file, name);
    return this.http.post<Attachment>(`${API}/chat/attachments`, form);
  }

  // ------------------------------------------------------------------ hand-drawn SLD import
  sketchCatalogue(): Observable<{ version: string; symbols: SketchSymbol[] }> {
    return this.http.get<{ version: string; symbols: SketchSymbol[] }>(`${API}/sketches/catalogue`);
  }

  uploadSketch(file: Blob, name: string, fields: { substation?: string; feeder_name?: string; voltage_kv?: number }): Observable<SketchJob> {
    const form = new FormData();
    form.append('file', file, name);
    for (const [key, value] of Object.entries(fields)) {
      if (value !== undefined && value !== null && value !== '') form.append(key, String(value));
    }
    return this.http.post<SketchJob>(`${API}/sketches`, form);
  }

  /** A drawing the platform made (its PNG or SVG export, a screenshot of the SLD editor), read exactly by the
   *  gridwright-vision service and saved as a feeder at once. 422 `not_exact`: not such a drawing (upload it as a sketch);
   *  503: the service is not configured or not running. */
  importExactSld(file: Blob, name: string, fields: { substation?: string; feeder_name?: string; voltage_kv?: number }): Observable<ExactImport> {
    const form = new FormData();
    form.append('file', file, name);
    for (const [key, value] of Object.entries(fields)) {
      if (value !== undefined && value !== null && value !== '') form.append(key, String(value));
    }
    return this.http.post<ExactImport>(`${API}/sketches/exact`, form);
  }

  sketch(id: string): Observable<SketchView> {
    return this.http.get<SketchView>(`${API}/sketches/${id}`);
  }

  correctSketch(id: string, corrections: Record<string, unknown>[]): Observable<SketchView> {
    return this.http.post<SketchView>(`${API}/sketches/${id}/corrections`, { corrections });
  }

  approveSketch(id: string, acceptWarnings: boolean): Observable<{ feeder: { code: string; name: string }; validation: Record<string, any> }> {
    return this.http.post<{ feeder: { code: string; name: string }; validation: Record<string, any> }>(
      `${API}/sketches/${id}/approve`, { accept_warnings: acceptWarnings });
  }

  /** Settle the review with stated assumptions; with `approve`, create the feeder when no error remains. */
  autoCompleteSketch(id: string, approve = true): Observable<SketchAutoComplete> {
    return this.http.post<SketchAutoComplete>(`${API}/sketches/${id}/auto-complete`, { approve });
  }

  rejectSketch(id: string): Observable<SketchJob> {
    return this.http.post<SketchJob>(`${API}/sketches/${id}/reject`, {});
  }

  reprocessSketch(id: string): Observable<SketchJob> {
    return this.http.post<SketchJob>(`${API}/sketches/${id}/process`, {});
  }

  decide(threadId: string, actionId: string, approve: boolean): Observable<any> {
    return this.http.post(`${API}/chat/threads/${threadId}/actions/${actionId}`, { approve });
  }

  /** Stream one chat turn as Server-Sent Events (fetch + ReadableStream so it can be aborted). */
  /** The chat models the user can pick (only configured providers); "auto" is the default order. */
  /** Slash commands for the chat box menu (backend agents/commands.py). */
  chatCommands(): Observable<{ commands: SlashCommand[] }> {
    return this.http.get<{ commands: SlashCommand[] }>(`${API}/chat/commands`);
  }

  chatModels(): Observable<{ auto: boolean; models: ChatModelOption[] }> {
    return this.http.get<{ auto: boolean; models: ChatModelOption[] }>(`${API}/chat/models`);
  }

  /** Metrics of the AI calls, live and over a period (the chat's /usage panel). */
  llmUsage(period: UsagePeriod): Observable<LlmUsage> {
    return this.http.get<LlmUsage>(`${API}/chat/usage`, { params: { period } });
  }

  /** One recent AI call with its prompt and reply (kept while the app runs). */
  llmCall(id: string): Observable<LlmCallDetail> {
    return this.http.get<LlmCallDetail>(`${API}/chat/usage/calls/${encodeURIComponent(id)}`);
  }

  async streamMessage(
    threadId: string | null,
    body: { content: string; attachments: string[]; context?: ScreenContext; model?: string | null },
    onEvent: (event: ChatEvent) => void,
    signal: AbortSignal,
  ): Promise<void> {
    const response = await fetch(`${API}/chat/threads/${threadId ?? 'new'}/messages`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(body),
      signal,
    });
    if (!response.ok || !response.body) {
      throw new Error(`Chat request failed (${response.status})`);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let index: number;
      while ((index = buffer.indexOf('\n\n')) >= 0) {
        const block = buffer.slice(0, index);
        buffer = buffer.slice(index + 2);
        const data = block
          .split('\n')
          .filter((line) => line.startsWith('data: '))
          .map((line) => line.slice(6))
          .join('\n');
        if (data) onEvent(JSON.parse(data) as ChatEvent);
      }
    }
  }
}

/** A model offered in the chat's model picker. `id` is "<provider>::<model>". */
export interface ChatModelOption {
  id: string;
  provider: string;
  provider_label: string;
  model: string;
}

/** POST /sketches/exact: a platform drawing read exactly and saved as a feeder. */
export interface ExactImport {
  feeder_code: string;
  feeder_name: string;
  substation_code: string;
  /** embedded (the PNG export carried its diagram) | vector (SVG) | render (read from the pixels) */
  mode: string;
  devices: number;
  symbols: number;
  issues: { kind: string; message: string; severity: string }[];
}
