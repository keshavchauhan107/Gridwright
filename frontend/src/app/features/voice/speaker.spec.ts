import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ECHO_MS, FALSE_ALARMS, LOST_MS, PAUSE_AFTER_MS, Playing, QUIET, Speaker, cutsIn, isEcho } from './speaker';

/** A voice the test drives: `sound()` is its first sound, `finish()` the end of the text. */
class FakePlaying implements Playing {
  readonly log: string[] = [];
  finish!: () => void;
  readonly over = new Promise<void>((resolve) => (this.finish = resolve));
  heardMs = 0;

  constructor(readonly text: string, readonly sound: () => void) {}
  played(): number {
    return this.heardMs;
  }
  volume(level: number): void {
    this.log.push(`volume ${level}`);
  }
  pause(): void {
    this.log.push('pause');
  }
  resume(): void {
    this.log.push('resume');
  }
  stop(): void {
    this.log.push('stop');
  }
}

describe('Speaker (docs/voice-agent.md §9)', () => {
  let said: FakePlaying[];
  /** What the server was told. */
  let told: [string | null, number][];
  let speaker: Speaker;
  const last = () => said[said.length - 1];
  /** A reply that is being heard. */
  const reading = (text = 'S 7 is the longest line.') => {
    speaker.say(text);
    last().sound();
    return last();
  };

  beforeEach(() => {
    vi.useFakeTimers();
    said = [];
    told = [];
    speaker = new Speaker((text, heard) => (said.push(new FakePlaying(text, heard)), last()), (text, ms) => told.push([text, ms]));
  });
  afterEach(() => vi.useRealTimers());

  it('reads one reply at a time, the newest, and tells the server from the first sound to the last', async () => {
    speaker.say('One moment.');
    expect(told).toEqual([]); // nothing is heard yet
    last().sound();
    expect(speaker.speaking()).toBe(true);
    expect(speaker.aloud()).toEqual({ text: 'One moment.', playedMs: 0 });
    speaker.say('Added T R 2.');
    expect(said.map((p) => p.text)).toEqual(['One moment.', 'Added T R 2.']);
    expect(said[0].log).toEqual(['stop']);
    said[0].finish(); // its end does not end the new one
    await Promise.resolve();
    expect(speaker.speaking()).toBe(true);
    last().sound();
    last().finish();
    await Promise.resolve();
    expect(speaker.speaking()).toBe(false);
    expect(told).toEqual([['One moment.', 0], [null, 0], ['Added T R 2.', 0], [null, 0]]);
  });

  it('gets quiet when somebody starts to talk, pauses, and ends with what they said', () => {
    const voice = reading();
    speaker.userSpeaks('u1');
    expect(voice.log).toEqual([`volume ${QUIET}`]);
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    expect(voice.log).toEqual([`volume ${QUIET}`, 'pause']);
    expect(told.at(-1)).toEqual([null, 0]);
    expect(speaker.aloud()).toBeNull();
    expect(speaker.speaking()).toBe(true); // it may go on
    expect(speaker.userDone('u1', false)).toBe(true);
    expect(voice.log.at(-1)).toBe('stop');
    expect(speaker.speaking()).toBe(false);
  });

  it('goes on after a noise, where it was', () => {
    const voice = reading();
    speaker.userSpeaks('u1');
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    voice.heardMs = 900;
    expect(speaker.userDone('u1', true)).toBe(false);
    expect(voice.log).toEqual([`volume ${QUIET}`, 'pause', 'volume 1', 'resume']);
    expect(told.at(-1)).toEqual(['S 7 is the longest line.', 900]);
  });

  it('only gets quieter for a cough that is over at once', () => {
    const voice = reading();
    speaker.userSpeaks('u1');
    expect(speaker.userDone('u1', true)).toBe(false);
    vi.advanceTimersByTime(1000);
    expect(voice.log).toEqual([`volume ${QUIET}`, 'volume 1']);
  });

  it('waits when a short word is over and still being recognised', () => {
    const voice = reading();
    speaker.userSpeaks('u1');
    speaker.userPauses();
    expect(voice.log.at(-1)).toBe('pause');
  });

  it('after false alarms it stops for words only, and a real interruption gives it one more try', () => {
    const voice = reading('A long answer.');
    const alarm = (id: string) => {
      const before = voice.log.length;
      speaker.userSpeaks(id);
      vi.advanceTimersByTime(PAUSE_AFTER_MS);
      speaker.userPauses();
      speaker.userDone(id, true);
      return voice.log.length > before;
    };
    for (let i = 0; i < FALSE_ALARMS; i++) expect(alarm(`u${i}`)).toBe(true);
    expect(alarm('echo')).toBe(false); // it reads on
    speaker.userSpeaks('u8');
    speaker.userSaid('u8'); // a partial with words that are not its own
    expect(voice.log.at(-1)).toBe('pause');
    speaker.userDone('u8', false);
    const next = reading('Another one.');
    speaker.userSpeaks('u9');
    expect(next.log).toEqual([`volume ${QUIET}`]);
    speaker.userDone('u9', true);
    speaker.userSpeaks('u10');
    expect(next.log).toEqual([`volume ${QUIET}`, 'volume 1']); // enough
  });

  it('a word or two over it ends it, also when they were misheard and mean nothing', () => {
    const voice = reading();
    speaker.userSpeaks('u1');
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    expect(speaker.userDone('u1', true, '12.')).toBe(true); // "stop"
    expect(voice.log.at(-1)).toBe('stop');
    expect(speaker.speaking()).toBe(false);
    // what a listener says while listening, talk in the room, and a noise do not
    for (const words of ['Okay.', 'Mm-hmm.', 'Thank you.', 'shall we have lunch at two', '']) {
      const next = reading();
      speaker.userSpeaks('u2');
      vi.advanceTimersByTime(PAUSE_AFTER_MS);
      expect(speaker.userDone('u2', true, words)).toBe(false);
      expect(next.log).not.toContain('stop');
    }
  });

  it('a word that was not said over it leaves it alone', () => {
    speaker.userSpeaks('u1'); // "hmm, so", while the app was still busy
    speaker.say('Added T R 2.');
    expect(said).toHaveLength(0);
    expect(speaker.userDone('u1', true, 'so')).toBe(false);
    expect(said.map((p) => p.text)).toEqual(['Added T R 2.']);
    last().sound();
    speaker.userSpeaks('u2');
    expect(speaker.userDone(undefined, true, 'so')).toBe(false); // nobody knows which one it was
    expect(last().log).not.toContain('stop');
  });

  it('a reply that comes while the user talks waits for them, and is dropped when they said something else', () => {
    speaker.userSpeaks('u2');
    speaker.say('S 7 is the longest line.');
    expect(said).toEqual([]);
    speaker.userDone('u2', true); // a cough
    expect(said.map((p) => p.text)).toEqual(['S 7 is the longest line.']);
    speaker.userSpeaks('u3');
    speaker.say('Added T R 2.');
    expect(said[0].log.at(-1)).toBe('stop'); // the newest counts
    expect(speaker.userDone('u3', false)).toBe(true);
    expect(said.length).toBe(1);
  });

  it('does not start between two sentences of the user', () => {
    speaker.userSpeaks('u1');
    speaker.userSpeaks('u2');
    speaker.userDone('u1', false);
    speaker.say('Zoomed.');
    expect(said).toEqual([]);
    speaker.userDone('u2', true);
    expect(said.length).toBe(1);
  });

  it('interrupted before its first sound, it is silent, and starts from the beginning after a noise', () => {
    speaker.say('Added T R 2.');
    speaker.userSpeaks('u1');
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    last().sound(); // the output has it, and holds it
    expect(told).toEqual([]);
    speaker.userDone('u1', true);
    expect(told).toEqual([['Added T R 2.', 0]]);
  });

  it('hush ends it, and what waits; there is something to repeat', () => {
    expect(speaker.hush()).toBe(false);
    expect(speaker.repeat()).toBe(false);
    reading('Added T R 2.');
    expect(speaker.hush()).toBe(true);
    speaker.userSpeaks('u1');
    speaker.say('Zoomed.');
    expect(speaker.hush()).toBe(true);
    speaker.userDone('u1', false);
    expect(said.length).toBe(1);
    expect(speaker.repeat()).toBe(true);
    expect(last().text).toBe('Zoomed.');
    speaker.keep('Only shown.');
    speaker.repeat();
    expect(last().text).toBe('Only shown.');
  });

  it('does not wait for ever for words that never come', () => {
    const voice = reading();
    speaker.userSpeaks('u1');
    vi.advanceTimersByTime(PAUSE_AFTER_MS);
    vi.advanceTimersByTime(LOST_MS);
    expect(voice.log.at(-1)).toBe('resume');
    speaker.userSpeaks('u2');
    speaker.nobodySpeaks(); // the microphone went off
    expect(speaker.aloud()).not.toBeNull();
  });

  it('knows its own words in the browser\'s speech recognition, for a moment after the last', () => {
    expect(speaker.recent()).toBeNull();
    reading('S 7 is the longest line, 840 metres.');
    expect(speaker.recent()).toBe('S 7 is the longest line, 840 metres.');
    speaker.hush();
    vi.advanceTimersByTime(ECHO_MS - 1);
    expect(speaker.recent()).toBe('S 7 is the longest line, 840 metres.');
    vi.advanceTimersByTime(1);
    expect(speaker.recent()).toBeNull();
  });
});

describe('cutsIn', () => {
  it.each([
    ['Stop!', true],
    ['12.', true],
    ['Wait, wait', true],
    ['no', true],
    ['hang on a second', false], // for the app to decide
    ['OK', false],
    ['Mhm.', false],
    ['Hmm', false],
    ['Uh-huh.', false],
    ['All right.', false],
    ['...', false],
    ['', false],
  ])('%s', (words, cuts) => expect(cutsIn(words)).toBe(cuts));
});

describe('isEcho', () => {
  const spoken = 'S 7 is the longest line, 840 metres. Shall I remove T R 9?';
  it.each([
    ['the longest line', true],
    ['is the longest line 840 meters', true], // one word heard wrong
    ['remove TR9', true],
    ['stop', false],
    ['no', false], // not in it as a word
    ['yes remove it', false],
    ['zoom in', false],
    ['', false],
  ])('%s', (heard, echo) => {
    expect(isEcho(heard, spoken)).toBe(echo);
    expect(isEcho(heard, null)).toBe(false);
  });
});
