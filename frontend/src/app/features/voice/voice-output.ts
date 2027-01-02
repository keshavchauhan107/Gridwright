import { API } from '../../core/api.service';
import type { Playing, VoiceOutput } from './speaker';

/** Once the server had no voice (it may be downloading it), the browser's own reads for so long before it is asked again. */
export const ASK_AGAIN_MS = 30_000;
/** Of the samples, when the answer does not say. */
const RATE = 24_000;
/** The first sound is due this long after its samples came: a busy computer must not cut it. */
const LEAD_S = 0.05;
/** How long the browser may take to open the loudspeakers, or to list its voices. */
const OPEN_MS = 1000;

/** What a reading sounds with: the samples of the speech service, or a voice of the browser. */
interface Sound {
  played(): number;
  volume(level: number): void;
  pause(): void;
  resume(): void;
  stop(): void;
}

/**
 * The voice that reads the replies (docs/voice-agent.md §9): the speech service's (POST /voice/speak: samples, streamed as
 * they are made), and where that has none a voice of this computer, through the browser. Never one of the browser's
 * voices that sends the text to a server.
 */
export class AppVoice {
  private askAgainAt = 0;

  readonly say: VoiceOutput = (text, heard) => {
    const reading = new Reading(heard);
    void this.read(text, reading).finally(() => reading.finish());
    return reading;
  };

  private async read(text: string, reading: Reading): Promise<void> {
    if (Date.now() >= this.askAgainAt) {
      if (await readByServer(text, reading)) return;
      this.askAgainAt = Date.now() + ASK_AGAIN_MS;
    }
    if (!reading.signal.aborted) await readByBrowser(text, reading);
  }
}

/** One text being said, also while there is no sound yet: a pause asked for then holds when it comes. */
class Reading implements Playing {
  readonly over: Promise<void>;
  finish!: () => void;
  private readonly abort = new AbortController();
  readonly signal = this.abort.signal;
  private sound: Sound | null = null;
  private level = 1;
  private paused = false;

  constructor(private readonly heard: () => void) {
    this.over = new Promise((resolve) => (this.finish = resolve));
  }

  sounds(sound: Sound): void {
    this.sound = sound;
    if (this.level !== 1) sound.volume(this.level);
    if (this.paused) sound.pause();
    this.heard();
  }

  played(): number {
    return this.sound?.played() ?? 0;
  }

  volume(level: number): void {
    this.level = level;
    this.sound?.volume(level);
  }

  pause(): void {
    this.paused = true;
    this.sound?.pause();
  }

  resume(): void {
    this.paused = false;
    this.sound?.resume();
  }

  stop(): void {
    this.abort.abort();
    this.sound?.stop();
    this.finish();
  }
}

// ---------------------------------------------------------------------- the speech service
/** False when the server has no voice; one that breaks off in the middle has said what it said. */
async function readByServer(text: string, reading: Reading): Promise<boolean> {
  let samples: Samples | null = null;
  try {
    const response = await fetch(`${API}/voice/speak`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
      signal: reading.signal,
    });
    if (!response.ok || !response.body) return false;
    samples = new Samples(Number(response.headers.get('X-Sample-Rate')) || RATE);
    const reader = response.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const first = samples.empty;
      if (first && !(await samples.opened())) return true; // no loudspeaker, or a page nobody has clicked on yet
      samples.push(value);
      if (first && !samples.empty) reading.sounds(samples);
    }
    await samples.end();
    return !samples.empty;
  } catch {
    return reading.signal.aborted || !!(samples && !samples.empty);
  } finally {
    if (!reading.signal.aborted) samples?.close(); // stopped: it closes itself once it has faded out
    else if (samples?.empty) samples.close();
  }
}

/** PCM16LE as it comes from the network, played piece after piece without a gap. */
class Samples implements Sound {
  private readonly ctx: AudioContext;
  private readonly gain: GainNode;
  private readonly pieces: { at: number; from: number; frames: number }[] = [];
  /** The first byte of a sample whose second is in the next piece. */
  private rest = new Uint8Array(0);
  /** When the next piece is due, on the context's clock, which stands still during a pause. */
  private due = 0;
  private frames = 0;
  private lastEnded: Promise<void> = Promise.resolve();

  constructor(private readonly rate: number) {
    this.ctx = new AudioContext({ sampleRate: rate, latencyHint: 'balanced' });
    this.gain = this.ctx.createGain();
    this.gain.connect(this.ctx.destination);
  }

  get empty(): boolean {
    return !this.frames;
  }

  async opened(): Promise<boolean> {
    await Promise.race([this.ctx.resume(), wait(OPEN_MS)]);
    return this.ctx.state === 'running';
  }

  push(bytes: Uint8Array): void {
    const all = new Uint8Array(this.rest.length + bytes.length);
    all.set(this.rest);
    all.set(bytes, this.rest.length);
    const frames = all.length >> 1;
    this.rest = all.slice(frames * 2);
    if (!frames) return;
    const buffer = this.ctx.createBuffer(1, frames, this.rate);
    const out = buffer.getChannelData(0);
    const view = new DataView(all.buffer);
    for (let i = 0; i < frames; i++) out[i] = view.getInt16(2 * i, true) / 32768;
    const source = this.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(this.gain);
    this.lastEnded = new Promise((resolve) => (source.onended = () => resolve()));
    const now = this.ctx.currentTime;
    if (this.due < now + 0.005) this.due = now + LEAD_S; // the first piece, or the voice fell behind
    source.start(this.due);
    this.pieces.push({ at: this.due, from: this.frames, frames });
    this.due += frames / this.rate;
    this.frames += frames;
  }

  /** Settles when everything pushed was heard. */
  end(): Promise<void> {
    return this.lastEnded;
  }

  played(): number {
    const now = this.ctx.currentTime;
    const piece = [...this.pieces].reverse().find((p) => p.at <= now);
    return piece ? (1000 * (piece.from + Math.min((now - piece.at) * this.rate, piece.frames))) / this.rate : 0;
  }

  volume(level: number): void {
    this.gain.gain.setTargetAtTime(level, this.ctx.currentTime, 0.03);
  }

  pause(): void {
    void this.ctx.suspend().catch(() => undefined);
  }

  resume(): void {
    void this.ctx.resume().catch(() => undefined);
  }

  stop(): void {
    this.gain.gain.setTargetAtTime(0, this.ctx.currentTime, 0.01); // cut off at once it would click
    setTimeout(() => this.close(), 60);
  }

  close(): void {
    if (this.ctx.state !== 'closed') void this.ctx.close().catch(() => undefined);
  }
}

// ---------------------------------------------------------------------- the browser
async function readByBrowser(text: string, reading: Reading): Promise<void> {
  const voice = await localVoice();
  if (!voice || reading.signal.aborted) return;
  const synth = speechSynthesis;
  await new Promise<void>((resolve) => {
    const words = new SpeechSynthesisUtterance(text);
    words.voice = voice;
    words.lang = voice.lang;
    let from = 0; // when it began, or went on after a pause
    let before = 0; // what was heard until then
    let sounding = false;
    const played = () => before + (sounding ? Date.now() - from : 0);
    const go = (on: boolean) => {
      before = played();
      from = Date.now();
      sounding = on;
    };
    words.onstart = () => {
      go(true);
      reading.sounds({
        played,
        volume: () => undefined, // it cannot change in the middle of a text
        pause: () => (go(false), synth.pause()),
        resume: () => (go(true), synth.resume()),
        stop: () => undefined, // below
      });
    };
    words.onend = words.onerror = () => resolve();
    reading.signal.addEventListener('abort', () => (synth.cancel(), synth.resume(), resolve()), { once: true });
    synth.cancel(); // one that hangs from before
    synth.speak(words);
  });
}

/** A voice that runs on this computer, in the language of the replies. */
async function localVoice(): Promise<SpeechSynthesisVoice | null> {
  const synth = globalThis.speechSynthesis;
  if (!synth) return null;
  if (!synth.getVoices().length) {
    await Promise.race([new Promise((resolve) => synth.addEventListener('voiceschanged', resolve, { once: true })), wait(OPEN_MS)]);
  }
  const voices = synth.getVoices().filter((v) => v.localService && v.lang.toLowerCase().startsWith('en'));
  return voices.find((v) => v.lang === navigator.language) ?? voices[0] ?? null;
}

function wait(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}
