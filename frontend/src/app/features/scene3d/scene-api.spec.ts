import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { SceneApi } from './scene-api';

describe('SceneApi', () => {
  const { signal } = new AbortController();
  let api: SceneApi;
  let calls: { url: string; body?: unknown }[];
  let answers: Response[];

  beforeEach(() => {
    calls = [];
    answers = [];
    vi.stubGlobal('fetch', (url: string, init: RequestInit) => {
      calls.push({ url, ...(init.body ? { body: JSON.parse(init.body as string) } : {}) });
      return Promise.resolve(answers.shift()!);
    });
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting()] });
    api = TestBed.inject(SceneApi);
  });
  afterEach(() => vi.unstubAllGlobals());

  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

  it('waits until a scene is built, and says that it does', async () => {
    answers = [json({ id: 'ab', status: 'queued', previous: 'aa' }, 202), json({ id: 'ab', status: 'building' }), json({ id: 'ab', status: 'done' })];
    const onBuild = vi.fn();
    expect((await api.open(['RVS-01'], signal, onBuild)).status).toBe('done');
    expect(calls).toEqual([
      { url: '/api/v1/scenes?wait=1', body: { feeders: ['RVS-01'] } }, { url: '/api/v1/scenes/ab?wait=10' }, { url: '/api/v1/scenes/ab?wait=10' },
    ]);
    expect(onBuild.mock.calls).toEqual([['aa'], [undefined]]);
  });

  it('opens a scene that is there without a word about building', async () => {
    answers = [json({ id: 'ab', status: 'done' })];
    const onBuild = vi.fn();
    await api.open(['RVS-01'], signal, onBuild);
    expect(onBuild).not.toHaveBeenCalled();
  });

  it('passes on what the services say about a problem', async () => {
    answers = [json({ id: 'ab', status: 'failed', error: { error: 'too_large', message: 'The area is too large' } })];
    await expect(api.open(['RVS-01'], signal, () => undefined)).rejects.toThrow('The area is too large');
    answers = [json({ detail: 'The 3D service is not running' }, 503)];
    await expect(api.open(['RVS-01'], signal, () => undefined)).rejects.toThrow('The 3D service is not running');
    answers = [new Response('<html>', { status: 502 })];
    await expect(api.file('ab', 'parts.bin', signal)).rejects.toThrow('could not be loaded (502)');
  });

  it('gives the map addresses of the ground that a worker can use, or none', async () => {
    answers = [json({ tiles: ['/api/v1/terrain/{z}/{x}/{y}.png?v=1'], tileSize: 512 })];
    expect((await api.terrain(signal))!.tiles).toEqual([`${location.origin}/api/v1/terrain/{z}/{x}/{y}.png?v=1`]);
    answers = [json({ detail: 'No elevation model' }, 404)];
    expect(await api.terrain(signal)).toBeNull();
  });

  it('asks for a part of the clearance report', async () => {
    answers = [json({ total: 3 }), json({ detail: 'open it again' }, 404)];
    expect(await api.clearances('ab', { feeder: 'RVS 01', rule: undefined, limit: 0 }, signal)).toEqual({ total: 3 });
    expect(calls).toEqual([{ url: '/api/v1/scenes/ab/clearances?feeder=RVS+01&limit=0' }]);
    await expect(api.clearances('ab', { limit: 0 }, signal)).rejects.toThrow('open it again');
  });

  it('asks for an element whatever characters its id has', async () => {
    const http = TestBed.inject(HttpTestingController);
    const found = api.element('ab', { kind: 'device', id: 'switch:A/1 #2', feeder: 'RVS-01' });
    http.expectOne('/api/v1/scenes/ab/elements/device/switch%3AA/1%20%232?feeder=RVS-01').flush({ id: 'switch:A/1 #2' });
    expect((await found).id).toBe('switch:A/1 #2');
    void api.element('ab', { kind: 'structure', id: 'P-1', feeder: '' });
    http.expectOne('/api/v1/scenes/ab/elements/structure/P-1');
  });
});
