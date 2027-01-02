import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ASK_AGAIN_MS, AppVoice } from './voice-output';

/** The sound card, with a clock the test moves. */
class FakeContext {
  static all: FakeContext[] = [];
  static blocked = false;
  state = 'suspended';
  currentTime = 0;
  readonly destination = {};
  readonly gains: [number, number][] = [];
  readonly sources: { at: number; samples: Float32Array<ArrayBuffer>; onended: (() => void) | null }[] = [];

  constructor(readonly options: { sampleRate: number }) {
    FakeContext.all.push(this);
  }
  createGain() {
    return { connect: () => undefined, gain: { setTargetAtTime: (level: number, at: number) => this.gains.push([level, at]) } };
  }
  createBuffer(_: number, frames: number) {
    const samples = new Float32Array(frames);
    return { samples, getChannelData: () => samples };
  }
  createBufferSource() {
    const source = {
      at: -1, samples: new Float32Array(0), onended: null as (() => void) | null, connect: () => undefined,
      set buffer(b: { samples: Float32Array<ArrayBuffer> }) {
        source.samples = b.samples;
      },
      start: (at: number) => (source.at = at),
    };
    this.sources.push(source);
    return source;
  }
  async resume() {
    if (FakeContext.blocked) await new Promise(() => undefined);
    this.state = 'running';
  }
  async suspend() {
    this.state = 'suspended';
  }
  async close() {
    this.state = 'closed';
    this.sources.at(-1)?.onended?.();
  }
}

/** The voices of the browser. */
class FakeSynthesis {
  spoken: { text: string; voice: { name: string }; onstart?: () => void; onend?: () => void }[] = [];
  readonly log: string[] = [];
  voices = [
    { name: 'Google US English', lang: 'en-US', localService: false },
    { name: 'Hedda', lang: 'de-DE', localService: true },
    { name: 'Heera', lang: 'en-IN', localService: true },
    { name: 'Zira', lang: 'en-US', localService: true },
  ];
  getVoices = () => this.voices;
  speak = (u: FakeSynthesis['spoken'][0]) => this.spoken.push(u);
  cancel = () => this.log.push('cancel');
  pause = () => this.log.push('pause');
  resume = () => this.log.push('resume');
  addEventListener = () => undefined;
}

const flush = async () => {
  for (let i = 0; i < 30; i++) await Promise.resolve();
};
/** `n` samples of the value `v`, as bytes. */
const pcm = (n: number, v = 16384) => new Uint8Array(new Int16Array(n).fill(v).buffer);

describe('AppVoice', () => {
  let asked: { text: string; signal: AbortSignal }[];
  let answer: () => Promise<Response>;
  let stream: ReadableStreamDefaultController<Uint8Array>;
  let synthesis: FakeSynthesis;
  const samples = async () =>
    new Response(new ReadableStream<Uint8Array>({ start: (c) => void (stream = c) }), { headers: { 'X-Sample-Rate': '1000' } });

  beforeEach(() => {
    asked = [];
    answer = samples;
    synthesis = new FakeSynthesis();
    FakeContext.all = [];
    FakeContext.blocked = false;
    vi.stubGlobal('AudioContext', FakeContext);
    vi.stubGlobal('speechSynthesis', synthesis);
    vi.stubGlobal('SpeechSynthesisUtterance', class { constructor(readonly text: string) {} });
    vi.stubGlobal('fetch', async (url: string, init: RequestInit) => {
      expect(url).toMatch(/\/voice\/speak$/);
      asked.push({ text: JSON.parse(String(init.body)).text, signal: init.signal! });
      return answer();
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  /** A reading, what was heard of it, and whether it is over. */
  function read(voice: AppVoice, text: string) {
    const seen = { heard: 0, over: false };
    const playing = voice.say(text, () => seen.heard++);
    void playing.over.then(() => (seen.over = true));
    return { playing, seen };
  }

  it('plays the samples as they come, one piece after the other', async () => {
    const { playing, seen } = read(new AppVoice(), 'Added T R 2.');
    await flush();
    expect(asked[0].text).toBe('Added T R 2.');
    expect(seen.heard).toBe(0); // not a sound yet
    const bytes = pcm(700);
    stream.enqueue(bytes.slice(0, 1001)); // half a sample is left over
    await flush();
    expect(seen.heard).toBe(1);
    const ctx = FakeContext.all[0];
    expect(ctx.options.sampleRate).toBe(1000);
    ctx.currentTime = 0.3;
    stream.enqueue(bytes.slice(1001));
    await flush();
    expect(ctx.sources.map((s) => [s.at, s.samples.length])).toEqual([[0.05, 500], [0.55, 200]]);
    expect(ctx.sources[1].samples[0]).toBe(0.5);
    expect(playing.played()).toBeCloseTo(250);
    ctx.currentTime = 2; // the voice fell behind: what comes now is due now, and the gap is no speech
    stream.enqueue(pcm(100));
    await flush();
    expect(ctx.sources[2].at).toBeCloseTo(2.05);
    ctx.currentTime = 2.1;
    expect(playing.played()).toBeCloseTo(750);
    stream.close();
    await flush();
    expect(seen.over).toBe(false); // still sounding
    ctx.sources[2].onended!();
    await flush();
    expect(seen).toEqual({ heard: 1, over: true });
    expect(ctx.state).toBe('closed');
  });

  it('is quiet, pauses and goes on, also before the first sound', async () => {
    const { playing, seen } = read(new AppVoice(), 'Added T R 2.');
    playing.volume(0.2);
    playing.pause();
    await flush();
    stream.enqueue(pcm(500));
    await flush();
    const ctx = FakeContext.all[0];
    expect(seen.heard).toBe(1);
    expect(ctx.state).toBe('suspended');
    expect(ctx.gains).toEqual([[0.2, 0]]);
    playing.volume(1);
    playing.resume();
    await flush();
    expect(ctx.state).toBe('running');
    expect(ctx.gains.at(-1)).toEqual([1, 0]);
  });

  it('stops: the request ends, the sound fades out', async () => {
    vi.useFakeTimers();
    const { playing, seen } = read(new AppVoice(), 'Added T R 2.');
    await flush();
    stream.enqueue(pcm(500));
    await flush();
    const ctx = FakeContext.all[0];
    playing.stop();
    await flush();
    expect(asked[0].signal.aborted).toBe(true);
    expect(seen.over).toBe(true);
    expect(ctx.gains.at(-1)?.[0]).toBe(0);
    vi.advanceTimersByTime(100);
    expect(ctx.state).toBe('closed');
    expect(synthesis.spoken).toEqual([]); // the browser does not take over
  });

  it('a page nobody has clicked on yet makes no sound, and is not stuck', async () => {
    vi.useFakeTimers();
    FakeContext.blocked = true;
    const { seen } = read(new AppVoice(), 'Added T R 2.');
    await flush();
    stream.enqueue(pcm(500));
    await flush();
    await vi.advanceTimersByTimeAsync(1000);
    expect(seen).toEqual({ heard: 0, over: true });
  });

  it('without a voice on the server a voice of this computer reads, never one on the internet', async () => {
    vi.useFakeTimers();
    answer = async () => new Response('{}', { status: 503 });
    const voice = new AppVoice();
    const first = read(voice, 'Added T R 2.');
    await flush();
    expect(synthesis.spoken.map((u) => [u.text, u.voice.name])).toEqual([['Added T R 2.', 'Zira']]);
    synthesis.spoken[0].onstart!();
    expect(first.seen.heard).toBe(1);
    vi.advanceTimersByTime(700);
    first.playing.pause();
    vi.advanceTimersByTime(700);
    expect(first.playing.played()).toBe(700);
    first.playing.resume();
    vi.advanceTimersByTime(100);
    expect(first.playing.played()).toBe(800);
    synthesis.spoken[0].onend!();
    await flush();
    expect(first.seen.over).toBe(true);

    read(voice, 'Zoomed.');
    await flush();
    expect(asked.length).toBe(1); // the server is left alone for a while
    vi.advanceTimersByTime(ASK_AGAIN_MS);
    answer = samples;
    read(voice, 'Done.');
    await flush();
    expect(asked.length).toBe(2);
  });

  it('with no voice at all it is over at once', async () => {
    answer = async () => Promise.reject(new TypeError('offline'));
    synthesis.voices = synthesis.voices.filter((v) => !v.localService);
    const { seen } = read(new AppVoice(), 'Added T R 2.');
    await flush();
    expect(seen).toEqual({ heard: 0, over: true });
    vi.stubGlobal('speechSynthesis', undefined);
    const second = read(new AppVoice(), 'Added T R 2.');
    await flush();
    expect(second.seen.over).toBe(true);
  });
});
