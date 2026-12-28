import { createLibrary, createParser, defineComponent } from '@openuidev/lang-core';

import { ChatStep } from '../../core/models';
import { answerHead, answerTail, kindOf, liveTurn, stepTree } from './chat-program';
import { CHAT_SCHEMAS, SCHEMAS } from './schema';

// The same components the chat renders, without Angular: the parser validates the programs against their schemas.
const library = createLibrary({
  root: 'Stack',
  components: Object.entries({ ...SCHEMAS, ...CHAT_SCHEMAS }).map(([name, s]) =>
    defineComponent({ name, description: s.description, props: s.props, component: null }),
  ),
});

function parsed(program: string | null) {
  expect(program).toBeTruthy();
  const result = createParser(library.toJSONSchema()).parse(program!);
  expect(result.meta.errors).toEqual([]);
  expect(result.meta.unresolved).toEqual([]);
  return result.root!;
}

const lookup: ChatStep = {
  agent: 'supervisor', tool: 'hierarchy_search', status: 'done', args: { query: 'Meadow View' },
  title: 'Looking up Meadow View among feeders', summary: '8 matches: **MEADOW VIEW**, LOTUS COURT',
};
const study: ChatStep = {
  agent: 'engineer', tool: 'run_study', status: 'done', args: { feeder: 'HLTP-11KV-009008', study_types: ['growth'] },
  title: 'Run study', summary: 'Done', details: ['Sending HLTP-11KV-009008 to the study service'],
};
const delegate: ChatStep = {
  agent: 'supervisor', tool: 'delegate', status: 'done', args: { agent: 'engineer', task: 'Run a load growth study' },
  title: 'Asking the engineer specialist: Run a load growth study', summary: 'Voltage stays within limits',
};

describe('chat programs', () => {
  it('tags each tool with a type', () => {
    expect(kindOf('hierarchy_search')).toBe('Lookup');
    expect(kindOf('run_study')).toBe('Study');
    expect(kindOf('what_if')).toBe('Study');
    expect(kindOf('delegate')).toBe('Specialist');
    expect(kindOf('create_feeder')).toBe('Edit');
    expect(kindOf('something_new')).toBe('Tool');
  });

  it('nests a specialist\'s steps under its delegation, stored or live', () => {
    const stored = stepTree([lookup, { ...delegate, steps: [study] }]);
    const live = stepTree([lookup, { ...delegate, status: 'running' }, study]);
    for (const tree of [stored, live]) {
      expect(tree.map((s) => s.kind)).toEqual(['Lookup', 'Specialist']);
      expect(tree[1].steps?.map((s) => s.title)).toEqual(['Run study']);
      expect(tree[1].steps?.[0].agent).toBeUndefined(); // the parent already names the specialist
    }
    expect(stored[0].input).toEqual(['query: Meadow View']);
    expect(stored[0].summary).toBe('8 matches: MEADOW VIEW, LOTUS COURT'); // markdown stripped
    expect(stored[1].steps?.[0].output).toEqual(['Done', 'Sending HLTP-11KV-009008 to the study service']);
  });

  it('writes valid OpenUI programs for every part of a message', () => {
    const parts = {
      steps: [lookup, { ...delegate, steps: [study] }],
      text: 'Load growth of **20 %** keeps the voltage within limits.\n\n- min 0.96 pu',
      fallback: 'the model timed out',
      meta: { time: '12.4 s', model: 'Built-in planner', modelId: 'planner' },
      followUps: ['Validate HLTP-11KV-009008', 'What if load grows 40 % "next year"?'],
    };
    const head = parsed(answerHead(parts));
    expect(JSON.stringify(head)).toContain('Steps');
    expect(JSON.stringify(head)).toContain('Text');
    const tail = JSON.stringify(parsed(answerTail(parts)));
    for (const name of ['Callout', 'Meta', 'FollowUps']) expect(tail).toContain(name);
    parsed(liveTurn('Engineer specialist: deciding the next step', [{ task: 'Run the study', status: 'in_progress' }], [
      lookup, { ...delegate, status: 'running' }, { ...study, status: 'running', live: [{ key: 'a', text: 'Solving' }] },
    ]));
  });

  it('folds the reasoning into the step it leads to', () => {
    const think = (title: string, details: string[] = []): ChatStep => ({
      agent: 'supervisor', tool: 'thinking', status: 'done', args: {}, title, summary: '', details,
    });
    const tree = stepTree([
      think('I need to locate the feeder first.', ['The user named it.']),
      lookup,
      think('Now I can answer.'),
    ]);
    expect(tree.map((s) => s.kind)).toEqual(['Lookup', 'Thinking']);
    expect(tree[0].why).toEqual(['I need to locate the feeder first.', 'The user named it.']);
    expect(tree[1].title).toBe('Now I can answer.'); // nothing after it: stays a row of its own
    // a specialist's reasoning folds into its own nested step
    const nested = stepTree([{ ...delegate, steps: [think('Run growth to 40 %.'), study] }]);
    expect(nested[0].steps?.map((s) => s.title)).toEqual(['Run study']);
    expect(nested[0].steps?.[0].why).toEqual(['Run growth to 40 %.']);
  });

  it('shows the plan once: the latest todo list when stored, none while running', () => {
    const plan = (statuses: string[]): ChatStep => ({
      agent: 'supervisor', tool: 'write_todos', status: 'done', title: 'Planning the steps', summary: 'Done',
      args: { todos: statuses.map((status, i) => ({ task: `Task ${i + 1}`, status })) },
    });
    const steps = [plan(['in_progress', 'pending']), lookup, plan(['completed', 'in_progress'])];
    const stored = stepTree(steps);
    expect(stored.map((s) => s.kind)).toEqual(['Plan', 'Lookup']);
    expect(stored[0].title).toBe('Planned 2 steps');
    expect(stored[0].output).toEqual(['✓ Task 1', '◐ Task 2']);
    expect(stepTree(steps, true).map((s) => s.kind)).toEqual(['Lookup']);
  });

  it('accepts the panel the backend writes for /usage', () => {
    // backend agents/genui: UiBuilder.usage
    const root = parsed('root = Stack([gp1])\ngp1 = UsagePanel("today")') as any;
    expect(root.props.children[0]).toMatchObject({ typeName: 'UsagePanel', props: { period: 'today' } });
  });

  it('leaves out empty parts', () => {
    expect(answerHead({ steps: [], text: '' })).toBeNull();
    expect(answerTail({ steps: [], text: 'x', meta: null, followUps: [] })).toBeNull();
  });
});
