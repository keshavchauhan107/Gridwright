import { signal } from '@angular/core';

/** What dictation reports back: the draft to show, and errors worth telling the user about. */
export interface VoiceCallbacks {
  /** The draft text as it should look now: what was typed before + what has been said (final and in-progress). */
  text: (draft: string) => void;
  /** The draft text before dictation started (so speech is added to it, not replacing it). */
  base: () => string;
  error: (message: string) => void;
  /**
   * Each settled phrase as it is recognised (voice commands are routed from here). Return false to leave it out of
   * the draft.
   */
  segment?: (said: string) => boolean;
}

const ERRORS: Record<string, string> = {
  'not-allowed': 'Microphone access is blocked. Allow it for this site in the browser (the icon in the address bar) and try again.',
  'service-not-allowed': 'Microphone access is blocked. Allow it for this site in the browser and try again.',
  'audio-capture': 'No microphone was found. Check that one is connected and not used by another app.',
  network: 'Voice input needs an internet connection (the browser sends the audio to its speech service).',
  'language-not-supported': 'Voice input does not support this language in this browser.',
};

/**
 * Speech recognition with the browser's Web Speech API. Each settled phrase goes to `segment` (VoiceController routes
 * it through POST /voice/route and carries out the decision; it returns false so nothing is written here) and words in
 * progress are exposed as `interim` for the voice line; `text` receives the draft as it would look with the kept
 * phrases added after `base`. Recognition is continuous and restarts by itself after pauses (browsers end a session
 * after a few seconds of silence) until the user stops it, sends the message or an error ends it. Chrome and Edge
 * support it; Firefox does not, and the mic button then says so.
 */
export class VoiceInput {
  private readonly Speech = (globalThis as any).SpeechRecognition ?? (globalThis as any).webkitSpeechRecognition;
  private recognition: any = null;
  private wanted = false; // the user wants to keep listening (restart after the browser ends a session)
  private base = ''; // the draft before this dictation
  private final = ''; // what has been said and settled, across restarts
  readonly supported = !!this.Speech;
  readonly listening = signal(false);
  /** Words being recognised right now (not final yet), for the "Listening…" hint. */
  readonly interim = signal('');

  constructor(private readonly cb: VoiceCallbacks) {}

  toggle(): void {
    if (this.listening()) this.stop();
    else this.start();
  }

  /** Stop listening, keeping what was said. */
  stop(): void {
    this.wanted = false;
    this.listening.set(false);
    this.interim.set('');
    const r = this.recognition;
    this.recognition = null; // its late events are ignored: the draft stays as shown (and empty after a send)
    try {
      r?.abort();
    } catch { /* already stopped */ }
  }

  private start(): void {
    if (!this.supported) {
      this.cb.error('Voice input is not available in this browser. Use Chrome or Edge to dictate.');
      return;
    }
    this.wanted = true;
    this.base = this.cb.base();
    this.final = '';
    this.listening.set(true);
    this.open();
  }

  private open(): void {
    const r = new this.Speech();
    r.lang = navigator.language?.startsWith('en') ? navigator.language : 'en-IN';
    r.continuous = true;
    r.interimResults = true;
    r.maxAlternatives = 1;
    r.onresult = (e: any) => {
      let interim = '';
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const said: string = e.results[i][0].transcript;
        if (!e.results[i].isFinal) interim = join(interim, said);
        else if (this.cb.segment?.(said.trim()) !== false) this.final = join(this.final, said);
      }
      this.interim.set(interim);
      this.cb.text(join(join(this.base, this.final), interim));
    };
    r.onerror = (e: any) => {
      if (e.error === 'no-speech' || e.error === 'aborted') return; // silence: onend restarts
      this.wanted = false;
      this.cb.error(ERRORS[e.error] ?? `Voice input stopped (${e.error}).`);
    };
    r.onend = () => {
      if (this.wanted && this.recognition === r) {
        try {
          r.start(); // carry on after a pause
          return;
        } catch { /* fall through: could not restart */ }
      }
      if (this.recognition === r) {
        this.listening.set(false);
        this.interim.set('');
        this.cb.text(join(this.base, this.final)); // drop any unfinished words' guess, keep the settled text
      }
    };
    this.recognition = r;
    try {
      r.start();
    } catch {
      this.wanted = false;
      this.listening.set(false);
      this.cb.error('Voice input could not start. Try again.');
    }
  }
}

/** `a` then `b` with one space between, keeping `a` as is when `b` is empty. */
export function join(a: string, b: string): string {
  const x = a.replace(/\s+$/, '');
  const y = b.trim();
  if (!x) return y;
  if (!y) return a;
  return `${x} ${y}`;
}
