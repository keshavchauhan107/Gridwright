import { signal } from '@angular/core';

/** One text being said (`voice-output.ts`; tests pass a fake). */
export interface Playing {
  /** Settles when nothing more is heard of it: it was said, it was stopped, or there is no voice. */
  readonly over: Promise<void>;
  /** How much of it has been heard, in ms. */
  played(): number;
  /** The volume, from 0 to 1. */
  volume(level: number): void;
  pause(): void;
  resume(): void;
  stop(): void;
}

/** Starts to say `text`. `heard` is called once, with its first sound. */
export type VoiceOutput = (text: string, heard: () => void) => Playing;

/** The volume while it is not clear yet that the user is talking. */
export const QUIET = 0.2;
/** Speech shorter than this is a cough or a door: the voice only gets quieter. */
export const PAUSE_AFTER_MS = 350;
/** After so many interruptions by nothing (a noisy room, its own echo) the voice waits for words before it pauses. */
export const FALSE_ALARMS = 2;
/** For so long after its last sound the voice may still come back from the browser's speech recognition. */
export const ECHO_MS = 1500;
/** What listeners say while they go on listening. */
const LISTENING =
  /^(?:ok(?:ay)?|yes|yeah|yep|right|sure|good|great|fine|nice|cool|wow|all ?right|alright|thanks|thank you|i see|got it|[hm ]+|u+h+(?: ?huh)?|a+h+a*|o+h+)$/;
/** Words that are not decided after so long never will be: the voice does not wait for them any longer. */
export const LOST_MS = 30_000;

interface Saying {
  text: string;
  playing: Playing;
  /** Its first sound was there. */
  heard: boolean;
  paused: boolean;
}

/**
 * The app's side of a spoken conversation (docs/voice-agent.md §9): it reads one reply at a time, the newest, and lets
 * the user interrupt.
 *
 * When somebody starts to talk the voice gets quiet, and after a moment it pauses. What was said decides the rest: a
 * command, a question or "stop" ends it, and so does any other word or two said over it (`cutsIn`); its own echo, a
 * cough or talk that is not for the app lets it go on. A reply that comes while the user is talking waits until they are
 * done, and is dropped when they said something else.
 *
 * `report` tells the server what is heard in the room at the moment, so that the voice in the microphone is not taken
 * for the user.
 */
export class Speaker {
  /** A reply is being read, or was interrupted and may go on. */
  readonly speaking = signal(false);

  private now: Saying | null = null;
  /** What to say when the user is done. */
  private held: string | null = null;
  private last = '';
  /** What was heard before, and until when. */
  private ended = { text: '', at: -Infinity };
  /** The utterances that have begun and are not decided, and whether the voice was heard when they began. */
  private readonly open = new Map<string, boolean>();
  private falseAlarms = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private patience: ReturnType<typeof setTimeout> | null = null;

  constructor(
    private readonly output: VoiceOutput,
    private readonly report: (text: string | null, playedMs: number) => void,
  ) {}

  /** Read a reply, in place of the one being read. */
  say(text: string): void {
    this.last = text;
    this.end();
    if (this.open.size) this.held = text;
    else this.start(text);
  }

  /** A reply that is only shown, for `repeat`. */
  keep(text: string): void {
    this.last = text;
  }

  /** The last reply once more; false when there was none. */
  repeat(): boolean {
    if (this.last) this.say(this.last);
    return !!this.last;
  }

  /** Be silent. True when something was being said, or about to be. */
  hush(): boolean {
    const spoke = !!this.now || this.held !== null;
    this.held = null;
    this.end();
    return spoke;
  }

  // ------------------------------------------------------------------ what the microphone hears
  /** Somebody has begun to talk, or something sounds like it. */
  userSpeaks(utterance: string): void {
    this.open.set(utterance, !!this.now?.heard);
    if (this.patience) clearTimeout(this.patience);
    this.patience = setTimeout(() => this.nobodySpeaks(), LOST_MS);
    if (!this.now || this.now.paused || this.falseAlarms >= FALSE_ALARMS) return;
    this.now.playing.volume(QUIET);
    this.clearTimer();
    this.timer = setTimeout(() => this.pause(), PAUSE_AFTER_MS);
  }

  /** There are words in it, and not those of the voice. */
  userSaid(utterance: string): void {
    if (this.open.has(utterance)) this.pause();
  }

  /** They have stopped, soon: what they said is being recognised, and the voice waits for that. */
  userPauses(): void {
    if (this.timer) this.pause();
  }

  /**
   * It is decided what the words do. `nothing`: they were not for the app, and the voice goes on, unless they were a
   * word or two said over it. True when they interrupted it.
   */
  userDone(utterance: string | undefined, nothing: boolean, words = ''): boolean {
    const over = utterance !== undefined && !!this.open.get(utterance);
    if (utterance !== undefined) this.open.delete(utterance);
    if (!nothing || (over && this.now && cutsIn(words))) {
      // where there is an echo there will be more of it: one more try, not two
      if (this.now) this.falseAlarms = Math.min(this.falseAlarms, FALSE_ALARMS - 1);
      return this.hush();
    }
    if (this.open.size) return false;
    if (this.held !== null) this.start(this.held);
    else if (this.now) this.goOn(this.now);
    return false;
  }

  /** The microphone is off, or the stream broke: nobody is talking to the app any more. */
  nobodySpeaks(): void {
    if (this.patience) clearTimeout(this.patience);
    this.patience = null;
    this.open.clear();
    this.userDone(undefined, true);
  }

  // ------------------------------------------------------------------ for the server
  /** What is heard in the room now, for a stream that has just been opened. */
  aloud(): { text: string; playedMs: number } | null {
    const now = this.now;
    return now?.heard && !now.paused ? { text: now.text, playedMs: now.playing.played() } : null;
  }

  /** What the voice may have said into the words just recognised (browser speech has no times for them). */
  recent(): string | null {
    if (this.now?.heard) return this.now.text;
    return Date.now() - this.ended.at < ECHO_MS ? this.ended.text : null;
  }

  // ------------------------------------------------------------------ inside
  private start(text: string): void {
    this.held = null;
    const saying: Saying = { text, playing: SILENT, heard: false, paused: false };
    this.now = saying;
    this.speaking.set(true);
    saying.playing = this.output(text, () => {
      if (this.now !== saying) return;
      saying.heard = true;
      if (!saying.paused) this.report(text, 0);
    });
    void saying.playing.over.then(() => {
      if (this.now === saying) this.end();
    });
  }

  private pause(): void {
    this.clearTimer();
    const now = this.now;
    if (!now || now.paused) return;
    now.paused = true;
    now.playing.pause();
    if (now.heard) this.report(null, 0);
  }

  private goOn(now: Saying): void {
    const waiting = this.timer !== null;
    this.clearTimer();
    if (!now.paused && !waiting) return; // nobody interrupted it
    this.falseAlarms++;
    now.playing.volume(1);
    if (!now.paused) return;
    now.paused = false;
    now.playing.resume();
    if (now.heard) this.report(now.text, now.playing.played());
  }

  private end(): void {
    this.clearTimer();
    const now = this.now;
    this.now = null;
    this.speaking.set(false);
    if (!now) return;
    now.playing.stop();
    if (!now.heard) return;
    this.ended = { text: now.text, at: Date.now() };
    if (!now.paused) this.report(null, 0);
  }

  private clearTimer(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }
}

/**
 * A word or two said over the voice mean "stop", also when the recogniser made "12" of it: a short word on its own is what
 * it mishears most. Not "okay" or "mhm".
 */
export function cutsIn(words: string): boolean {
  const said = words.toLowerCase().replace(/[^\p{L}\p{N}\s]/gu, ' ').trim().replace(/\s+/g, ' ');
  return !!said && said.split(' ').length <= 2 && !LISTENING.test(said);
}

/** The words are the voice's own, heard by the microphone: most of them are in what it is saying. */
export function isEcho(heard: string, spoken: string | null): boolean {
  const said = letters(spoken ?? '');
  const words = heard.split(/\s+/).map(letters).filter(Boolean);
  if (!said || !words.length) return false;
  const all = new Set((spoken ?? '').split(/\s+/).map(letters));
  const own = words.filter((w) => (w.length > 2 ? said.includes(w) : all.has(w) || /\d/.test(w)));
  return own.length >= words.length * 0.6;
}

function letters(text: string): string {
  return text.toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
}

/** Until the output has answered. */
const SILENT: Playing = {
  over: new Promise(() => undefined), played: () => 0, volume: () => undefined, pause: () => undefined, resume: () => undefined, stop: () => undefined,
};
