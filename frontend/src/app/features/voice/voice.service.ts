import { HttpClient } from '@angular/common/http';
import { Injectable, Injector, computed, inject, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { API } from '../../core/api.service';
import type { VoiceDecision } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';
import type { VoiceController } from './voice-controller';
import type { VoiceMode } from './voice-decision';

export type { VoiceMode };
export type VoiceEngine = 'gridwright-voice' | 'browser';

/** GET /voice/status: which speech engine the main app offers. */
export interface VoiceStatus {
  engine: VoiceEngine | string;
  /** GRIDWRIGHT_VOICE_URL is set (the service may still be down). */
  configured?: boolean;
  reachable?: boolean;
  language?: string | null;
  model?: string | null;
  /**
   * Why the engine is `browser` although Gridwright Voice is configured and reachable: `loading` (the speech model is
   * still loading), `unauthorised` (the app's API key was rejected), another upstream code, or a message.
   */
  error?: string | null;
  /** The voice agent may look through the camera, when there is one. */
  camera?: boolean;
  /** The replies to what is said may be read aloud. */
  replies?: boolean;
}

/** Texts for GET /voice/status `error` codes and the stream's upstream error codes (docs/voice-control.md §7.1). */
const FALLBACK_REASONS: Record<string, string> = {
  loading: 'Gridwright Voice is loading the speech model; using browser speech for now',
  unauthorised: 'Gridwright Voice rejected the app\'s API key; using browser speech',
  busy: 'Gridwright Voice is busy with other sessions; using browser speech',
};

/**
 * The toast shown when browser speech is used instead of Gridwright Voice: the known codes get their text, another code
 * (one word) is named, a message (from the server) is shown as is, and with neither the generic text is used.
 */
export function fallbackNotice(code?: string | null, message?: string | null): string {
  const raw = code?.trim() ?? '';
  const known = FALLBACK_REASONS[raw.toLowerCase()];
  if (known) return known;
  const text = message?.trim() || (raw && !/\s/.test(raw) ? `Gridwright Voice is not available (${raw})` : raw);
  return text ? `${text.replace(/[.;\s]+$/, '')}; using browser speech` : 'Gridwright Voice is not available; using browser speech';
}

/** What the app asked by voice and still wants to know. `confirm`: a yes or no answers it. */
export interface VoiceQuestion {
  text: string;
  confirm: boolean;
}

/** The answer to a question asked by voice, with the question as it was heard. */
export interface VoiceReply {
  asked: string;
  text: string;
}

/** The composer the voice writes into (dictation), and photos of the camera go to. */
export interface VoiceComposer {
  draft(): string;
  setDraft(text: string): void;
  addFiles(files: File[]): void;
}

const MODE_KEY = 'gridplan.voiceMode';
const REPLIES_KEY = 'gridplan.voiceReplies';
/** How long the recognised command ("✓ Schematic view") stays in the composer. */
const RECOGNISED_MS = 2600;
/** How long a question stays open; the server forgets it after the same time (`ASK_TTL_S`). */
export const QUESTION_MS = 90_000;
/** How long an answer stays when nothing else is said. */
export const REPLY_MS = 60_000;

/**
 * Gridwright Voice in the browser (docs/voice-control.md): what the composer shows and binds to (the mic, the mode, the
 * engine, what is heard). The engines and the decisions live in `VoiceController`, a lazy chunk loaded the first
 * time the mic is used, so the initial bundle carries only this state.
 *
 * Engines: `gridwright-voice` when GET /voice/status says so and the service is reachable (mic → AudioWorklet → 16 kHz
 * PCM16 → WS /voice/stream), else `browser` (the Web Speech API). Modes: `command` (default; what is said is carried
 * out) and `dictate` (it is typed into the composer, nothing is sent). With either engine every settled sentence is
 * routed (POST /voice/route or the stream's `final` decision) and carried out for the mode in force at that moment.
 * In dictate mode the words appear in the composer as they are spoken (`LiveDraft`).
 */
@Injectable({ providedIn: 'root' })
export class VoiceService {
  private readonly http = inject(HttpClient);
  private readonly injector = inject(Injector);
  private readonly store = inject(WorkspaceStore);

  readonly mode = signal<VoiceMode>(readMode());
  readonly status = signal<VoiceStatus | null>(null);
  /** The engine the mic uses now (Gridwright Voice falls back to the browser when it is down). */
  readonly engine = signal<VoiceEngine>('browser');
  readonly engineLabel = computed(() => (this.engine() === 'gridwright-voice' ? 'Gridwright Voice (local speech service)' : 'Browser speech'));
  /** Whether this browser can capture speech with the engine in use. */
  readonly supported = computed(() => (this.engine() === 'gridwright-voice' ? canStream() : hasBrowserSpeech()));
  /** Starting: loading the voice code, opening the stream, waiting for the microphone. */
  readonly connecting = signal(false);
  readonly listening = computed(() => this.controller()?.listening() ?? false);
  /** The mic is off after a stop, but Gridwright Voice is still recognising the last words (the stream closes when done). */
  readonly finishing = computed(() => this.controller()?.finishing() ?? false);
  /** Words being recognised right now (not settled yet). */
  readonly partial = computed(() => this.controller()?.partial() ?? '');
  /** The command just carried out, e.g. "Schematic view", shown briefly. */
  readonly recognised = signal<string | null>(null);
  /** The app's open question ("Remove TR 7 with load LD 1?"), answered by voice or with the buttons. */
  readonly question = signal<VoiceQuestion | null>(null);
  /** The answer to what was asked by voice, until something else is said. */
  readonly reply = signal<VoiceReply | null>(null);
  /** The user wants the replies to what they say read aloud (they do unless they switched it off). */
  readonly replies = signal(readReplies());
  /** The server allows it. */
  readonly canReply = computed(() => !!this.status()?.replies);
  /** A reply is being read aloud. */
  readonly speaking = computed(() => this.controller()?.speaker.speaking() ?? false);
  /** What the voice agent is looking at a picture of, to answer from it. */
  readonly looking = computed(() => this.controller()?.looking()?.at ?? null);
  readonly helpOpen = this.store.voiceHelpOpen;
  /** The composer dictation types into (null while none is shown). */
  composer: VoiceComposer | null = null;
  /** GET /voice/status has answered (or failed). */
  readonly statusReady: Promise<void>;

  private readonly controller = signal<VoiceController | null>(null);
  private loading: Promise<VoiceController> | null = null;
  /** The user still wants to listen (false after stop, while the voice code loads). */
  private wanted = false;
  private recognisedTimer: ReturnType<typeof setTimeout> | null = null;
  private questionTimer: ReturnType<typeof setTimeout> | null = null;
  private replyTimer: ReturnType<typeof setTimeout> | null = null;

  constructor() {
    this.statusReady = this.loadStatus();
    globalThis.navigator?.mediaDevices?.addEventListener?.('devicechange', () => void this.offerCamera());
  }

  /** The composer registers itself for dictation; returns the unregister function. */
  attach(composer: VoiceComposer): () => void {
    this.composer = composer;
    return () => {
      if (this.composer === composer) this.composer = null;
    };
  }

  /** The mic button: start, or stop; pressed while the last words are still being recognised, it gives them up. */
  toggle(): void {
    if (this.listening() || this.connecting() || this.finishing()) this.stop();
    else void this.start();
  }

  async start(): Promise<void> {
    if (this.listening() || this.connecting()) return;
    this.wanted = true;
    this.connecting.set(true);
    let controller: VoiceController;
    try {
      controller = await this.load();
    } catch {
      this.store.notify('Voice input could not be loaded. Reload the page and try again.', 'error');
      return;
    } finally {
      this.connecting.set(false);
    }
    if (this.wanted) await controller.start();
  }

  /**
   * Stop listening. With Gridwright Voice the last utterance is still flushed and carried out (the voice line shows
   * "Finishing…" meanwhile); a second stop during that wait closes the stream at once and gives the last words up.
   */
  stop(): void {
    this.wanted = false;
    this.controller()?.stop();
  }

  /** Switch mode; each sentence is carried out for the mode in force when it settles, so nothing restarts. */
  setMode(mode: VoiceMode): void {
    if (mode === this.mode()) return;
    this.mode.set(mode);
    try {
      localStorage.setItem(MODE_KEY, mode);
    } catch { /* storage unavailable */ }
    this.controller()?.modeChanged();
  }

  /** Read the replies aloud or not; what is being read ends at once. */
  setReplies(on: boolean): void {
    this.replies.set(on);
    try {
      localStorage.setItem(REPLIES_KEY, on ? 'on' : 'off');
    } catch { /* storage unavailable */ }
    if (!on) this.controller()?.speaker.hush();
  }

  /**
   * The composer sent its message: a reply still being read is over, and so is dictation (command mode keeps listening,
   * hands-free). Words still being recognised at that moment belong to the sent message and are discarded, not typed
   * into the emptied composer.
   */
  messageSent(): void {
    this.controller()?.speaker.hush();
    if (this.mode() !== 'dictate') return;
    this.wanted = false;
    this.controller()?.messageSent();
  }

  openHelp(): void {
    this.store.openPanel('help');
  }

  /** Show the command just carried out for a moment. */
  showRecognised(label: string): void {
    this.recognised.set(label);
    if (this.recognisedTimer) clearTimeout(this.recognisedTimer);
    this.recognisedTimer = setTimeout(() => this.recognised.set(null), RECOGNISED_MS);
  }

  /** Every decision says which question is open now, if any; one that did not come from the server says nothing. */
  asks(decision: Pick<VoiceDecision, 'ask' | 'question'>): void {
    if (decision.question === undefined) return;
    const open = this.question();
    const text = decision.question?.trim() || null;
    if (text && text === open?.text) return; // the same one, whose time runs on
    if (this.questionTimer) clearTimeout(this.questionTimer);
    this.questionTimer = text ? setTimeout(() => this.question.set(null), QUESTION_MS) : null;
    this.question.set(text ? { text, confirm: decision.ask === 'confirm' } : null);
  }

  /** Show an answer, or (null) take the one on screen away. */
  showReply(reply: VoiceReply | null): void {
    if (this.replyTimer) clearTimeout(this.replyTimer);
    this.replyTimer = reply ? setTimeout(() => this.reply.set(null), REPLY_MS) : null;
    this.reply.set(reply);
  }

  /** The Yes / No buttons: the word goes the way of a spoken one, in either mode and with the microphone off. */
  async answer(word: 'yes' | 'no'): Promise<void> {
    this.asks({ question: null }); // one click answers it; the server's decision says what is open then
    await (await this.load()).route(word, { mode: 'command', button: true });
  }

  /** Ask the main app which engine to use (again after Gridwright Voice was down). */
  async loadStatus(): Promise<void> {
    try {
      const status = await firstValueFrom(this.http.get<VoiceStatus>(`${API}/voice/status`));
      this.status.set(status);
      this.engine.set(status?.engine === 'gridwright-voice' && status.reachable !== false && canStream() ? 'gridwright-voice' : 'browser');
    } catch {
      this.engine.set('browser'); // no voice endpoints: Web Speech as before
    }
    void this.offerCamera();
  }

  /** Offer the camera when the server allows it and this computer has one; one that is on stays on. */
  private async offerCamera(): Promise<void> {
    const offered = !!this.status()?.camera && (await hasCamera());
    const now = this.store.camera();
    if (offered && now === null) this.store.camera.set('off');
    else if (!offered && now === 'off') this.store.camera.set(null);
  }

  private load(): Promise<VoiceController> {
    this.loading ??= import('./voice-controller').then((m) => {
      const controller = this.injector.get(m.VoiceController);
      this.controller.set(controller);
      return controller;
    });
    this.loading.catch(() => (this.loading = null)); // a failed chunk load can be retried
    return this.loading;
  }
}

/** The Web Speech API (Chrome, Edge; not Firefox). */
export function hasBrowserSpeech(): boolean {
  return typeof globalThis !== 'undefined' && !!((globalThis as any).SpeechRecognition ?? (globalThis as any).webkitSpeechRecognition);
}

/** Microphone capture and WebSockets (a secure context: https or localhost). */
function canStream(): boolean {
  return typeof WebSocket !== 'undefined' && typeof navigator !== 'undefined' && !!navigator.mediaDevices?.getUserMedia;
}

/** Whether there is a camera, which the browser tells before it may be used (a secure context: https or localhost). */
async function hasCamera(): Promise<boolean> {
  try {
    return (await navigator.mediaDevices.enumerateDevices()).some((d) => d.kind === 'videoinput');
  } catch {
    return false;
  }
}

function readReplies(): boolean {
  try {
    return localStorage.getItem(REPLIES_KEY) !== 'off';
  } catch {
    return true;
  }
}

function readMode(): VoiceMode {
  try {
    return localStorage.getItem(MODE_KEY) === 'dictate' ? 'dictate' : 'command';
  } catch {
    return 'command';
  }
}
