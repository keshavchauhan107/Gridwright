import { describe, expect, it } from 'vitest';

import { LiveDraft } from './live-draft';

function make(initial = '') {
  let writes = 0;
  const composer = {
    text: initial,
    draft: () => composer.text,
    setDraft: (t: string) => {
      composer.text = t;
      writes++;
    },
  };
  const live = new LiveDraft(() => composer);
  return { composer, live, writes: () => writes };
}

describe('LiveDraft (dictation written into the composer as it is spoken)', () => {
  it('shows the words in progress after what was typed and replaces them with the settled phrase', () => {
    const { composer, live } = make('Note:');
    live.interim('hel');
    live.interim('hello wor');
    expect(composer.text).toBe('Note: hello wor');
    live.hold('hello world'); // settled: stays while the decision is fetched
    live.interim('');
    expect(composer.text).toBe('Note: hello world');
    live.settle('hello world', 'hello world');
    expect(composer.text).toBe('Note: hello world');
    live.interim('and');
    expect(composer.text).toBe('Note: hello world and');
    live.drop('and more'); // a control or noise: the words in progress go
    expect(composer.text).toBe('Note: hello world');
  });

  it('a decision that types other text replaces the phrase ("type hello" types hello)', () => {
    const { composer, live } = make();
    live.hold('type hello');
    expect(composer.text).toBe('type hello');
    live.settle('hello', 'type hello');
    expect(composer.text).toBe('hello');
  });

  it('held phrases resolve independently, in either order', () => {
    const { composer, live } = make();
    live.hold('first phrase');
    live.hold('dictation off');
    live.interim('thi');
    expect(composer.text).toBe('first phrase dictation off thi');
    live.drop('dictation off');
    expect(composer.text).toBe('first phrase thi');
    live.settle('first phrase', 'first phrase');
    expect(composer.text).toBe('first phrase thi');
  });

  it("Gridwright Voice: a final leaves another utterance's partial words alone", () => {
    const { composer, live } = make();
    live.interim('and then', 'u2'); // u2 began before u1's final arrived
    live.settle('hello world', 'hello world', 'u1');
    expect(composer.text).toBe('hello world and then');
    live.settle('and then some', 'and then some', 'u2');
    expect(composer.text).toBe('hello world and then some');
  });

  it("the user's edits win", () => {
    const { composer, live } = make();
    live.interim('hello');
    composer.text = 'Dear team, hello'; // typed before our words: they stay in progress
    live.interim('hello world');
    expect(composer.text).toBe('Dear team, hello world');
    composer.text = 'Dear team, hello world!'; // edited our words: they are theirs now
    live.interim('hello world again');
    expect(composer.text).toBe('Dear team, hello world! hello world again');
  });

  it('keep() turns words in progress into text; reset() forgets without writing', () => {
    const { composer, live, writes } = make('A');
    live.interim('b c');
    live.keep();
    expect(composer.text).toBe('A b c');
    live.interim('d');
    expect(composer.text).toBe('A b c d');
    const n = writes();
    live.reset();
    expect(writes()).toBe(n);
    composer.text = ''; // the composer emptied the draft after a send
    live.drop('d');
    expect(composer.text).toBe('');
    expect(writes()).toBe(n); // nothing of ours to remove: no write
    live.settle('new words', 'new words');
    expect(composer.text).toBe('new words');
  });

  it('does nothing without a composer', () => {
    const live = new LiveDraft(() => null);
    live.interim('x');
    live.hold('x');
    live.settle('x', 'x');
    live.drop('x');
    live.keep();
  });
});
