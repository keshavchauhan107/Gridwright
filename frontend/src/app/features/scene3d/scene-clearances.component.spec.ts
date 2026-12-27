import { ComponentFixture, TestBed } from '@angular/core/testing';

import { Clearance, ClearanceReport, SceneApi } from './scene-api';
import { SceneClearancesComponent } from './scene-clearances.component';

type Part = Parameters<SceneApi['clearances']>[1];

const finding = (n: number, rule: string, more: Partial<Clearance> = {}): Clearance => ({
  rule, element: { kind: 'section', id: `S${n}`, feeder: 'RVS-01' }, voltage: 'mv', span: `13.8 kV, 35 m between P${n} and P${n + 1}`,
  text: `${n / 10} m above the ground, 6 m needed`, doubts: [], suggestions: [], lonlat: [-50, -20], span_m: 35, direction_deg: 90,
  distance_m: n / 10, required_m: 6, ...more,
});
const report: ClearanceReport = {
  checked: { lv: 700, mv: 500, hv: 34 }, total: 31, findings: [],
  rules: [{ rule: 'street', text: 'Above streets', findings: 30, doubtful: 1, worst_m: 5.9 },
    { rule: 'building', text: 'Beside buildings', findings: 1, doubtful: 0, worst_m: 0.6 }],
  surroundings: { used: true, missing: 0 },
  sources: { mv: { title: 'NORM-1436, Overhead lines, medium voltage', url: 'https://example.com/norm' } }, notes: ['Counted at the greatest sag'],
};
const all: Record<string, Clearance[]> = {
  street: Array.from({ length: 30 }, (_, i) => finding(i + 1, 'street')),
  building: [finding(99, 'building', { doubts: ['The height of P99 is not in the data'], suggestions: [{ text: 'One more pole' }], building_height_m: 5 })],
};

/** Until answers, effects and the browser's own events are through. */
const settle = async () => {
  for (let i = 0; i < 4; i++) await new Promise((done) => setTimeout(done));
};

describe('SceneClearancesComponent', () => {
  let fixture: ComponentFixture<SceneClearancesComponent>;
  let asked: (Part & { scene: string })[];
  let answer: (part: Part) => Promise<ClearanceReport>;
  let shown: (Clearance | null)[];

  beforeEach(() => {
    [asked, shown] = [[], []];
    answer = ({ rule, offset = 0, limit }) => Promise.resolve({ ...report, findings: (all[rule ?? ''] ?? []).slice(offset, offset + limit) });
    const clearances: SceneApi['clearances'] = (scene, part) => {
      asked.push({ scene, ...part });
      return answer(part);
    };
    TestBed.configureTestingModule({ providers: [{ provide: SceneApi, useValue: { clearances } }] });
  });

  const start = async (feeders = 1) => {
    fixture = TestBed.createComponent(SceneClearancesComponent);
    for (const [name, value] of Object.entries({ scene: { id: 'ab', status: 'done' }, feeder: 'RVS-01', feeders })) fixture.componentRef.setInput(name, value);
    fixture.componentInstance.show.subscribe((f) => shown.push(f));
    fixture.autoDetectChanges();
    await settle();
  };
  const page = () => fixture.nativeElement as HTMLElement;
  const buttons = (part: string) => [...page().querySelectorAll('button')].filter((b) => b.textContent!.includes(part));
  const press = async (part: string) => {
    buttons(part)[0].click();
    await settle();
  };
  const unfold = async (rule: string) => {
    page().querySelector<HTMLDetailsElement>(`[data-rule=${rule}]`)!.open = true;
    await settle();
  };

  it('lists the broken rules, and the findings of one a part at a time', async () => {
    await start();
    expect(asked).toEqual([{ scene: 'ab', feeder: undefined, limit: 0 }]);
    expect(page().textContent).toContain('31 places on 1,234 spans');
    expect([...page().querySelectorAll('[data-rule] summary')].map((s) => s.textContent!.trim())).toEqual(['Above streets 30', 'Beside buildings 1']);
    await unfold('street');
    expect(buttons('above the ground')).toHaveLength(25);
    await press('Show more');
    expect(asked.at(-1)).toEqual({ scene: 'ab', feeder: undefined, rule: 'street', offset: 25, limit: 25 });
    expect(buttons('above the ground')).toHaveLength(30);
    expect(buttons('Show more')).toHaveLength(0);
  });

  it('shows a finding, what it rests on, what would help and the rule it is about', async () => {
    await start();
    await unfold('building');
    expect(buttons('between P99 and P100')[0].textContent).toContain('doubtful');
    await press('between P99 and P100');
    expect(shown).toEqual(all['building']);
    const detail = page().querySelector('[data-testid=clearance-detail]')!;
    expect([...detail.children].map((li) => li.textContent)).toEqual(['One more pole', 'The height of P99 is not in the data', 'Rule from NORM-1436']);
    expect(detail.querySelector('a')!.href).toBe('https://example.com/norm');
    await press('between P99 and P100');
    expect(shown.at(-1)).toBeNull();
    expect(page().querySelector('[data-testid=clearance-detail]')).toBeNull();
  });

  it('reports on the open feeder, or on all that the scene shows', async () => {
    await start(3);
    expect(asked).toEqual([{ scene: 'ab', feeder: 'RVS-01', limit: 0 }]);
    await unfold('street');
    await press('above the ground');
    await press('All 3 feeders');
    expect(asked.at(-1)).toEqual({ scene: 'ab', feeder: undefined, limit: 0 });
    expect(shown.at(-1)).toBeNull(); // it was one of the other list
    fixture.componentRef.setInput('feeder', 'RVS-02'); // a finding of another feeder opens that feeder
    await settle();
    expect(asked).toHaveLength(3);
    await press('RVS-02');
    expect(asked.at(-1)!.feeder).toBe('RVS-02');
  });

  it('checks the new scene after an edit, and forgets an answer about the old one', async () => {
    let late: (r: ClearanceReport) => void = () => undefined;
    answer = () => new Promise((done) => (late = done));
    await start();
    expect(page().textContent).toContain('Measuring');
    const old = late;
    fixture.componentRef.setInput('scene', { id: 'cd', status: 'done' });
    await settle();
    expect(asked.map((a) => a.scene)).toEqual(['ab', 'cd']);
    old({ ...report, total: 7 });
    await settle();
    expect(page().textContent).toContain('Measuring');
    late({ ...report, total: 0, rules: [] });
    await settle();
    expect(page().textContent).toContain('None of 1,234 spans is too close');
  });

  it('says when a part of the map is missing', async () => {
    answer = () => Promise.resolve({ ...report, surroundings: { used: false, missing: 4 } });
    await start();
    expect(page().textContent).toContain('streets and buildings were not checked');
    answer = () => Promise.resolve({ ...report, surroundings: { used: true, missing: 1 } });
    fixture.componentRef.setInput('scene', { id: 'cd', status: 'done' });
    await settle();
    expect(page().textContent).toContain('A part of the map could not be loaded');
  });

  it('says when there are no overhead lines', async () => {
    answer = () => Promise.resolve({ ...report, checked: { lv: 0, mv: 0, hv: 0 }, total: 0, rules: [], surroundings: { used: false, missing: 0 } });
    await start();
    expect(page().textContent).toContain('There are no overhead lines');
    expect(page().textContent).not.toContain('were not checked');
  });

  it('says what went wrong, and tries again', async () => {
    const good = answer;
    answer = () => Promise.reject(new Error('The 3D service is not running'));
    await start();
    expect(page().querySelector('[role=alert]')!.textContent).toBe('The 3D service is not running');
    answer = good;
    await press('Try again');
    expect(page().textContent).toContain('31 places');
  });
});
