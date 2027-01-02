import { ComponentFixture, TestBed } from '@angular/core/testing';

import { Captures, creditOf, offAt, placeIn } from './captures';
import { CaptureInfo, Match, Placement, SceneApi } from './scene-api';
import { SceneCapturesComponent } from './scene-captures.component';

const HERE: [number, number] = [-50, -20];
const placement = (more: Partial<Placement> = {}): Placement =>
  ({ lon: -50, lat: -20, height: 0, turn: 0, scale: 1, by: 'photos', points: [], ...more });
const capture = (id: string, more: Partial<CaptureInfo> = {}): CaptureInfo =>
  ({ id, name: `Yard ${id}`, status: 'done', area: [[0, 0], [9, 0], [9, 9]], placement: placement(), bounds: [-51, -21, -49, -19], ...more });
const point = (k: number, more: Partial<Match> = {}): Match => ({ at: [k, 0, 0], lon: k, lat: 0, name: `P${k}`, ...more });
const settle = async () => {
  for (let i = 0; i < 4; i++) await new Promise((done) => setTimeout(done));
};

/** The service of captures: tells what it was asked. Each point is off as many centimetres as its number. */
class FakeApi {
  list: CaptureInfo[] = [capture('b'), capture('a', { placement: null, bounds: undefined })];
  asked: unknown[] = [];
  fails = '';
  captures = () => (this.fails ? Promise.reject(new Error(this.fails)) : Promise.resolve([...this.list]));
  capture = (id: string) => Promise.resolve(this.list.find((c) => c.id === id)!);
  deleteCapture = (id: string) => Promise.resolve(void this.asked.push(['delete', id]));
  addCapture = (_: Blob, about: unknown, sent: (share: number) => void) => {
    this.asked.push(about);
    sent(0.5);
    const found = capture('n', { name: 'New', status: 'preparing', progress: 0.3, step: 'Cutting tiles', placement: null });
    this.list.push({ ...found, status: 'done' });
    return Promise.resolve(found);
  };
  placeCapture = (id: string, where: { points: Match[] } | { lon: number; lat: number }, save: boolean) => {
    this.asked.push([id, where, save]);
    const all = 'points' in where ? where.points : [];
    const points = all.map((p, i) => ({ ...p, error_m: (i + 1) / 100, ...(all.length > 3 ? { without_it_m: (i + 1) / 10 } : {}) }));
    return Promise.resolve(capture(id, { placement: placement({ by: 'points', points, enough_points: all.length > 3 }) }));
  };
}

describe('what is written about captures', () => {
  it('reads places as maps write them', () => {
    expect(placeIn('45.0352, -93.4158')).toEqual([-93.4158, 45.0352]);
    expect(placeIn(' 45.0352 -93.4158 ')).toEqual([-93.4158, 45.0352]);
    for (const text of ['', '45', 'here', '95, 10', '1, 2, 3', '45.0352, west']) expect(placeIn(text)).toBeNull();
  });

  it('names the authors with their address as a link', () => {
    const by = (credit: string, source_url = '') => creditOf(capture('a', { credit, source_url }));
    expect(by('Somebody, 2026. CC BY 4.0. https://example.org/set.')).toEqual({ text: 'Somebody, 2026. CC BY 4.0.', url: 'https://example.org/set' });
    expect(by('Somebody', 'https://example.org')).toEqual({ text: 'Somebody', url: 'https://example.org' });
    expect(by('Somebody', 'javascript:alert(1)')).toEqual({ text: 'Somebody', url: '' });
    expect(by('')).toBeNull();
  });

  it('judges a point by the others if there are enough', () => {
    expect(offAt(point(1, { error_m: 0.2, without_it_m: 0.5 }))).toBe(0.5);
    expect(offAt(point(1, { error_m: 0.2 }))).toBe(0.2);
  });
});

describe('Captures', () => {
  let api: FakeApi;
  let captures: Captures;
  beforeEach(async () => {
    api = new FakeApi();
    TestBed.configureTestingModule({ providers: [{ provide: SceneApi, useValue: api }] });
    captures = TestBed.inject(Captures);
    await captures.load();
  });

  it('draws those that are placed and not hidden', () => {
    expect(captures.all().map((c) => c.id)).toEqual(['a', 'b']);
    expect(captures.drawn().map((c) => c.id)).toEqual(['b']);
    const ground = captures.ground();
    captures.toggle('b');
    expect(captures.drawn()).toEqual([]);
    expect(captures.ground()).toBe(ground); // the ground stays, or the poles would sink
    captures.toggle('b');
    expect(captures.drawn().length).toBe(1);
  });

  it('places one: tries every point, and saves only at the end', async () => {
    await captures.place(captures.all()[0], HERE);
    expect(api.asked).toEqual([['a', { lon: -50, lat: -20 }, false]]);
    expect(captures.drawn().map((c) => c.id)).toEqual(['a']); // no other one is in the way
    captures.look({ capture: 'a', at: [1, 2, 3], place: [0, 0, 0] });
    expect(captures.strength()).toBeLessThan(0.5); // the model shows
    await captures.match({ lon: 5, lat: 6, name: 'Transformer T1' });
    expect(captures.strength()).toBe(1);
    expect(api.asked.at(-1)).toEqual(['a', { points: [{ at: [1, 2, 3], lon: 5, lat: 6, name: 'Transformer T1' }] }, false]);
    expect(captures.placing()!.points[0].error_m).toBe(0.01);
    await captures.save();
    expect(api.asked.at(-1)).toEqual(['a', { points: [{ at: [1, 2, 3], lon: 5, lat: 6, name: 'Transformer T1' }] }, true]);
    expect(captures.placing()).toBeNull();
    expect(captures.all()[0].placement!.by).toBe('points');
  });

  it('adds a file, follows its import and says what went wrong', async () => {
    await captures.add(new File(['x'], 'new.ply'), { name: 'New', credit: '', lon: 1, lat: 2, georeferenced: false });
    expect(captures.sending()).toBeNull();
    await vi.waitFor(() => expect(captures.all().find((c) => c.id === 'n')?.status).toBe('done'));
    api.fails = 'The 3D service is not running';
    await captures.load();
    expect(captures.problem()).toBe('The 3D service is not running');
  });
});

describe('the panel of captures', () => {
  let api: FakeApi;
  let captures: Captures;
  let fixture: ComponentFixture<SceneCapturesComponent>;
  const page = () => fixture.nativeElement as HTMLElement;
  const button = (name: string, from: ParentNode = page()) => [...from.querySelectorAll('button')].find((b) => b.textContent?.trim() === name)!;
  const row = (id: string) => page().querySelector(`[data-id=${id}]`)!;

  beforeEach(async () => {
    api = new FakeApi();
    TestBed.configureTestingModule({ providers: [{ provide: SceneApi, useValue: api }] });
    captures = TestBed.inject(Captures);
    await captures.load();
    fixture = TestBed.createComponent(SceneCapturesComponent);
    fixture.componentRef.setInput('centre', () => HERE);
    fixture.autoDetectChanges();
    await settle();
  });
  afterEach(() => vi.restoreAllMocks());

  it('says how each came to its place', async () => {
    expect(row('a').textContent).toContain('Not placed yet');
    expect(row('a').querySelector('input')!.disabled).toBe(true);
    expect(row('b').textContent).toContain('Placed by the positions of its photos');
    const points = [1, 2, 3, 4].map((k) => point(k, { error_m: 0.05, without_it_m: k / 10 }));
    captures.all.set([capture('b', { placement: placement({ by: 'points', points, enough_points: true, worst_m: 0.05 }) }),
      capture('c', { status: 'failed', error: { error: 'x', message: 'The file is damaged' } }),
      capture('d', { status: 'preparing', step: 'Cutting tiles', progress: 0.5 })]);
    await settle();
    expect(row('b').textContent).toContain('Placed with 4 points, off by 0.40 m at most');
    expect(row('c').textContent).toContain('The file is damaged');
    expect(row('d').textContent).toContain('Cutting tiles… 50%');
  });

  it('places one with points, and points at the one that does not fit', async () => {
    button('Place…', row('a')).click();
    await settle();
    const step = () => page().querySelector<HTMLElement>('[data-testid=capture-placing]')!;
    expect(step().dataset['step']).toBe('photographs');
    for (let k = 1; k <= 4; k++) {
      captures.look({ capture: 'a', at: [k, 0, 0], place: [0, 0, 0] });
      await settle();
      expect(step().dataset['step']).toBe('model');
      expect(button('Save this place').disabled).toBe(true);
      const typed = step().querySelector('input')!;
      typed.value = k === 1 ? 'somewhere' : `10, ${k}`;
      button('Set').click();
      await settle();
      if (k === 1) {
        expect(step().textContent).toContain('Write the latitude and then the longitude');
        await captures.match({ lon: 1, lat: 10, name: 'Pole P1' });
        await settle();
      }
      if (k < 4) expect(step().textContent).not.toMatch(/\d\.\d\d m/); // few points always fit, which says nothing
    }
    expect(step().textContent).toContain('Pole P1');
    expect(step().textContent).toContain('10.000000, 4.000000');
    expect(step().textContent).toContain('Off by 0.40 m at most, each point judged by the others.');
    expect(step().textContent).toContain('Point 4 does not fit the others');
    step().querySelector<HTMLElement>('[aria-label="Remove point 4"]')!.click();
    await settle();
    expect(captures.placing()!.points.length).toBe(3);
    button('Save this place').click();
    await settle();
    expect(captures.placing()).toBeNull();
    expect(row('a').textContent).toContain('Placed with 3 points: too few to tell how well');
  });

  it('adds a file with what is known about it', async () => {
    const file = new File(['x'], 'street corner.spz');
    const [input, name, credit, origin] = [...page().querySelectorAll<HTMLInputElement>('form input')];
    Object.defineProperty(input, 'files', { value: [file] });
    input.dispatchEvent(new Event('change'));
    await settle();
    expect(name.placeholder).toBe('street corner');
    credit.value = 'Somebody';
    origin.value = 'x';
    const send = () => page().querySelector('form')!.dispatchEvent(new Event('submit', { cancelable: true }));
    send();
    await settle();
    expect(api.asked).toEqual([]);
    expect(page().textContent).toContain('Write the latitude and then the longitude');
    origin.value = '10, 20';
    send();
    await settle();
    expect(api.asked).toEqual([{ name: 'street corner', credit: 'Somebody', lon: 20, lat: 10, georeferenced: true }]);
  });

  it('deletes one only after asking', async () => {
    const ask = vi.spyOn(globalThis, 'confirm').mockReturnValue(false);
    button('Delete', row('b')).click();
    await settle();
    expect(api.asked).toEqual([]);
    ask.mockReturnValue(true);
    button('Delete', row('b')).click();
    await settle();
    expect(api.asked).toEqual([['delete', 'b']]);
    expect(captures.all().map((c) => c.id)).toEqual(['a']);
  });
});
