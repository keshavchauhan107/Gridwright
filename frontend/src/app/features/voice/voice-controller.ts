import { HttpClient } from '@angular/common/http';
import { Injectable, InjectionToken, computed, effect, inject, signal, untracked } from '@angular/core';
import { TimeoutError, firstValueFrom, timeout } from 'rxjs';

import { API } from '../../core/api.service';
import { ChatService } from '../../core/chat.service';
import type { LookAt, ScreenContext, VoiceDecision } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';
import { VoiceInput } from '../chat/composer/voice-input';
import type { ClosedInfo, EngineUnavailable, GridVoiceSession, SessionOptions, StreamEvent } from './gridwright-voice-session';
import { LiveDraft } from './live-draft';
import { buildScreenContext } from './screen-context';
import { screenPicture } from './screen-picture';
import { Speaker, VoiceOutput, isEcho } from './speaker';
import { VoiceMode, VoiceTarget, applyDecision, chatFallback, typesIntoDraft } from './voice-decision';
import { AppVoice } from './voice-output';
import { VoiceService, fallbackNotice, hasBrowserSpeech } from './voice.service';

/** Screen changes are sent to the stream at most this often. */
const CONTEXT_DEBOUNCE_MS = 400;
/**
 * After the composer sent a message in dictate mode, a decision that would type into the (emptied) draft is dropped
 * when it arrives within this time: its words were said before or while the message went out (browser speech's
 * /voice/route call that was in flight at the send). Gridwright Voice finals are judged by their session instead.
 */
export const STALE_AFTER_SEND_MS = 1500;
/**
 * How long POST /voice/route may take: the voice model, then storing the edit. The sentences after it wait. The same
 * for POST /voice/look: the model that reads pictures, then one that answers without.
 */
const ROUTE_TIMEOUT_MS = 45_000;
/** POST /voice/gist: what to hear of a chat answer. No model is asked. */
const GIST_TIMEOUT_MS = 10_000;
/** The longest chat answer it takes. */
const GIST_MAX_CHARS = 100_000;
/** Browser speech has one utterance at a time, and no name for it. */
const BROWSER_UTTERANCE = 'browser';

/** What the controller uses of a GridVoiceSession (tests pass a fake). */
export type VoiceSession = Pick<GridVoiceSession, 'open' | 'stop' | 'close' | 'sendContext' | 'sendSpeaking'>;

/**
 * How a decision is applied: the phrase as routed, its Gridwright Voice utterance, whether its session was stopped by a
 * send, and the mode it was said in (default: the mode now).
 */
export interface ApplyOptions {
  said?: string;
  utterance?: string;
  stale?: boolean;
  mode?: VoiceMode;
  /** A Yes / No button, for the question shown: never the approval of something else. */
  button?: boolean;
  /** Browser speech: what the app was reading aloud, which may have got into the words. */
  speaking?: string | null;
}

/** Makes the stream session; the default loads the capture and stream code lazily, tests provide a fake. */
export const GRID_VOICE_SESSION = new InjectionToken<(opts: SessionOptions) => Promise<VoiceSession>>('GridVoiceSession', {
  providedIn: 'root',
  factory: () => async (opts) => new (await import('./gridwright-voice-session')).GridVoiceSession(opts),
});

/** Reads a reply aloud; tests provide a fake. */
export const VOICE_OUTPUT = new InjectionToken<VoiceOutput>('VoiceOutput', { providedIn: 'root', factory: () => new AppVoice().say });

/**
 * The voice engines and what a recognised sentence does (docs/voice-control.md §3, §6, §7.1). Loaded lazily by
 * VoiceService the first time the mic is used; the Gridwright Voice capture and stream code is a further lazy chunk.
 *
 * - `gridwright-voice`: WS /voice/stream (start → ready, PCM16 frames, `context` when the screen changes, `stop`); each
 *   `final` event carries the decision. After `stop` the stream stays open until the server has sent the last finals
 *   ("Finishing…"); a second stop gives them up. If the engine is unavailable the browser engine takes over.
 * - `browser`: the Web Speech API (composer/voice-input.ts). Every settled phrase is routed through POST /voice/route
 *   with the screen context, in both modes, and the decision is carried out like a Gridwright Voice final.
 *
 * In dictate mode the words appear in the composer as they are spoken (LiveDraft: in-progress words after what was
 * typed, replaced by the settled phrase; a control's or a stale final's words are removed). A send stops listening;
 * finals of words said before the send are discarded, not typed.
 *
 * A decision with `look` is not complete: the voice agent wants to see the screen, or what the user shows to the camera.
 * Once its actions are on screen a picture of that goes to POST /voice/look, and the answer is carried out like any
 * decision, unless something else was said in the meantime.
 *
 * What a decision has to `speak` is read aloud (`Speaker`), and so is the gist of a chat answer that was asked for by
 * voice. Talking interrupts it.
 */
@Injectable({ providedIn: 'root' })
export class VoiceController {
  private readonly http = inject(HttpClient);
  private readonly store = inject(WorkspaceStore);
  private readonly chat = inject(ChatService);
  private readonly voice = inject(VoiceService);
  private readonly createSession = inject(GRID_VOICE_SESSION);

  readonly listening = computed(() => this.streaming() || !!this.browser()?.listening());
  /** `stop` was sent to Gridwright Voice; the stream is open until the server has sent the last finals and closes it. */
  readonly finishing = signal(false);
  /** Words being recognised right now, for the voice line (in dictate mode they are in the composer instead). */
  readonly partial = computed(() => {
    if (this.voice.mode() === 'dictate') return '';
    const browser = this.browser();
    return browser ? browser.interim() : this.streamPartial();
  });

  /** The picture the voice agent looks at (`VoiceDecision.look`), until it has answered or something else is said. */
  readonly looking = signal<{ id: string; at: LookAt } | null>(null);
  /** Reads the replies aloud; the server hears of it, to know the voice from the user. */
  readonly speaker = new Speaker(inject(VOICE_OUTPUT), (text, playedMs) => this.session?.sendSpeaking(text, playedMs));

  private readonly streaming = signal(false);
  private readonly streamPartial = signal('');
  private readonly browser = signal<VoiceInput | null>(null);
  private session: VoiceSession | null = null;
  /** Dictation into the composer, live. */
  private readonly live = new LiveDraft(() => this.voice.composer);
  /** The decision being applied right now (its phrase's live words are replaced by what it types, or removed). */
  private applying: { phrase: string; utterance?: string; typed: boolean; looked: boolean; spoke: boolean } | null = null;
  /** The actions carried out last; done when they are on screen. */
  private shown: Promise<unknown> = Promise.resolve();
  /** Sessions stopped by a send in dictate mode: their remaining finals were said before the send and are dropped. */
  private readonly stoppedBySend = new WeakSet<VoiceSession>();
  /** When the composer last sent a message in dictate mode (0 = never). */
  private sentAt = 0;
  /** When the last words ended: a clip of the camera is of the seconds before. */
  private saidAt = 0;
  /** Bumped by stop(): a start still on its way (status, stream, microphone) is dropped. */
  private startTicket = 0;
  private contextTimer: ReturnType<typeof setTimeout> | null = null;
  private lastContext = '';
  /** This browser tab, for the server: it keeps what was drawn and asked per tab ("then two lines", "yes"). */
  private readonly sessionId = newSessionId();
  /** The sentences being routed, one after the other: the next may build on what the one before put on screen. */
  private routing: Promise<void> = Promise.resolve();

  constructor() {
    // While Gridwright Voice listens, send the screen context when it changes (debounced; the latest one routes).
    effect(() => {
      if (!this.streaming()) return;
      const context = buildScreenContext(this.store);
      const mode = this.voice.mode(); // dictating: the server sends nothing to the voice agent
      untracked(() => this.queueContext(context, mode));
    });
  }

  async start(): Promise<void> {
    if (this.listening() || this.voice.connecting()) return;
    if (this.finishing()) this.stopSession(false); // a new start gives the previous session's last words up
    const ticket = ++this.startTicket;
    this.voice.connecting.set(true);
    try {
      await this.voice.statusReady;
      // Gridwright Voice is configured but was down (or failed): it may be back
      const known = this.voice.status();
      if (this.voice.engine() === 'browser' && (known?.configured || known?.engine === 'gridwright-voice')) await this.voice.loadStatus();
      if (ticket !== this.startTicket) return; // stopped while waiting
      if (this.voice.engine() === 'gridwright-voice' && (await this.startGridVoice(ticket))) return;
    } finally {
      this.voice.connecting.set(false);
    }
    if (ticket !== this.startTicket) return;
    // Gridwright Voice is configured and reachable but cannot be used right now: say why before browser speech is used
    const status = this.voice.status();
    if (status?.configured && status.engine === 'browser' && status.error) this.store.notify(fallbackNotice(status.error), 'info');
    this.startBrowser();
  }

  /**
   * Stop listening, and reading aloud. With Gridwright Voice the last utterance is still flushed and carried out: the
   * stream stays open ("Finishing…") until the server closes it; stop() again during that wait closes it at once.
   */
  stop(): void {
    this.speaker.hush();
    this.speaker.nobodySpeaks();
    this.startTicket++;
    this.voice.connecting.set(false);
    this.stopSession(false);
    this.stopBrowser();
  }

  /**
   * The composer sent a message in dictate mode: stop listening, and drop what was still being recognised (the open
   * utterance is reset on the server; finals that still arrive from this session, or within STALE_AFTER_SEND_MS from
   * browser speech, were said before the send and are not typed into the emptied composer).
   */
  messageSent(): void {
    this.sentAt = Date.now();
    this.live.reset(); // the words shown went out with the message; the composer empties the draft itself
    this.startTicket++;
    this.voice.connecting.set(false);
    this.stopSession(true);
    this.stopBrowser();
  }

  /** The mode changed: words in progress leave the composer when dictation is off (they show in the voice line). */
  modeChanged(): void {
    if (this.voice.mode() !== 'dictate') this.live.interim('');
  }

  /**
   * Route a sentence (browser speech, a Yes / No button, or a Gridwright Voice final without a decision) and carry it out
   * in the mode it was said in, after the sentences before it.
   */
  route(text: string, opts: ApplyOptions = {}): Promise<void> {
    const said = text.trim();
    if (!said) return Promise.resolve();
    const mode = opts.mode ?? this.voice.mode();
    this.routing = this.routing
      .catch(() => undefined) // what went wrong with the sentence before was reported there
      .then(async () => this.apply(await this.decide(said, mode, opts.speaking ?? null), { ...opts, said, mode }));
    return this.routing;
  }

  /** The server's decision for a sentence on the screen as it is now. Dictated words never reach the voice agent there. */
  private async decide(said: string, mode: VoiceMode, speaking: string | null): Promise<VoiceDecision> {
    const context = buildScreenContext(this.store);
    const body = {
      text: said, context, thread_id: this.chat.threadId(), session_id: this.sessionId, mode, ...(speaking ? { speaking } : {}),
    };
    try {
      return await firstValueFrom(this.http.post<VoiceDecision>(`${API}/voice/route`, body).pipe(timeout(ROUTE_TIMEOUT_MS)));
    } catch (err) {
      if (err instanceof TimeoutError && mode === 'command') {
        // the server may still carry it out, so the assistant is not asked to do the same
        return { kind: 'none', text: said, say: 'No answer from the server in time. Check if it was done before you say it again', failed: true };
      }
      return chatFallback(said); // no router (older server): the assistant reads it, dictation types it
    }
  }

  /**
   * Carry out a decision. `said` is the phrase as routed (in dictate mode its words are already in the composer): a
   * decision that types replaces them, any other removes them. `stale`: the decision comes from a session stopped by
   * a send.
   */
  apply(decision: VoiceDecision, opts: ApplyOptions = {}): void {
    const phrase = (opts.said ?? decision.text ?? '').trim();
    const mode = opts.mode ?? this.voice.mode();
    // noise, or the app's own voice: it goes on where it was
    const nothing = decision.kind === 'none' && !decision.speak && !decision.look;
    const spoke = this.speaker.userDone(opts.utterance ?? BROWSER_UTTERANCE, nothing, decision.text ?? '');
    if (mode === 'command') this.voice.asks(decision); // dictated words leave an open question as it is
    if (opts.button && decision.kind === 'control') {
      this.store.notify('That question is no longer open. Say again what you want', 'info');
      return;
    }
    if (this.isStale(decision, mode, !!opts.stale)) {
      this.live.drop(phrase, opts.utterance);
      return;
    }
    const applying = { phrase, utterance: opts.utterance, typed: false, looked: this.looking() !== null, spoke };
    if (mode === 'command' && (decision.kind !== 'none' || decision.say || decision.look)) {
      this.looking.set(null); // something was said, not only a cough: what was asked before is over
      this.voice.showReply(null);
    }
    this.applying = applying;
    try {
      const label = applyDecision(decision, mode, this.target);
      if (!applying.typed) this.live.drop(phrase, opts.utterance); // a control, noise: its words go
      if (label) this.voice.showRecognised(label);
    } finally {
      this.applying = null;
    }
    // a click is answered aloud only in the middle of a conversation
    if (decision.speak) this.reply(decision.speak, !opts.button || this.listening());
    if (decision.look) void this.look(decision.look, decision.look_at ?? 'screen');
  }

  private reply(text: string, aloud = true): void {
    if (aloud && this.voice.replies()) this.speaker.say(text);
    else this.speaker.keep(text);
  }

  /** Ask the assistant what was said by voice, and read the gist of its answer: all of it is in the chat. */
  private async ask(text: string, model: string | null): Promise<void> {
    const waiting = this.chat.pending().length;
    await this.chat.send(text, [], { model });
    void this.chat.loadThreads();
    await this.readAnswer(this.chat.pending().length > waiting);
  }

  /** `approval`: the assistant wants to do something and waits for a yes, which may be said. */
  private async readAnswer(approval = false): Promise<void> {
    const answer = this.chat.messages().at(-1);
    if (answer?.role !== 'assistant' || !this.voice.replies() || !this.voice.canReply()) return; // cancelled, or silent
    const text = answer.content.slice(0, GIST_MAX_CHARS) + (approval ? '\n\nDo you approve it, yes or no?' : '');
    try {
      const gist = await firstValueFrom(this.http.post<{ speak: string }>(`${API}/voice/gist`, { text }).pipe(timeout(GIST_TIMEOUT_MS)));
      if (gist.speak) this.reply(gist.speak);
    } catch { /* it is in the chat */ }
  }

  /** Send the picture a decision asked for, once its actions are on screen, and carry out what is made of it. */
  private async look(id: string, at: LookAt): Promise<void> {
    const saidAt = this.saidAt;
    this.looking.set({ id, at });
    await this.shown.catch(() => undefined);
    const lens = at === 'screen' ? null : await this.store.cameraOn();
    const image = at === 'screen' ? await screenPicture(this.store) : ((await lens?.picture(at === 'clip' ? saidAt : undefined)) ?? null);
    if (this.looking()?.id !== id) return;
    if (image) lens?.sent(image);
    const context = buildScreenContext(this.store);
    const body = { look: id, image, context, thread_id: this.chat.threadId(), session_id: this.sessionId };
    let decision: VoiceDecision;
    try {
      decision = await firstValueFrom(this.http.post<VoiceDecision>(`${API}/voice/look`, body).pipe(timeout(ROUTE_TIMEOUT_MS)));
    } catch {
      decision = { kind: 'none', text: '', say: 'The picture could not be looked at. Ask again', failed: true };
    }
    if (this.looking()?.id !== id) return;
    this.looking.set(null);
    this.apply(decision, { mode: 'command' });
  }

  /** In dictate mode, words that were said before the composer sent its message must not be typed after it. */
  private isStale(decision: VoiceDecision, mode: VoiceMode, fromStoppedSession: boolean): boolean {
    if (mode !== 'dictate' || !typesIntoDraft(decision, mode)) return false;
    return fromStoppedSession || Date.now() - this.sentAt < STALE_AFTER_SEND_MS;
  }

  // ------------------------------------------------------------------ Gridwright Voice
  /** True when Gridwright Voice took over (listening, or the mic failed: told already); false to fall back to browser speech. */
  private async startGridVoice(ticket: number): Promise<boolean> {
    const context = buildScreenContext(this.store);
    const language = this.voice.status()?.language;
    let session!: VoiceSession;
    try {
      session = await this.createSession({
        url: streamUrl(),
        start: {
          context, thread_id: this.chat.threadId(), session_id: this.sessionId, mode: this.voice.mode(),
          replies: this.voice.replies() && this.voice.canReply(),
          ...(language ? { language } : {}),
        },
        onEvent: (e) => this.onStreamEvent(session, e),
        onClosed: (info) => this.onStreamClosed(session, info),
      });
    } catch {
      if (ticket !== this.startTicket) return true;
      return this.fallBack(fallbackNotice());
    }
    this.session = session;
    try {
      await session.open();
    } catch (err) {
      if (this.session === session) this.session = null;
      if (ticket !== this.startTicket) return true; // stopped meanwhile: nothing to report
      if (err instanceof Error && err.name === 'MicError') {
        this.store.notify(err.message, 'error');
        return true;
      }
      // the server said why (an error before ready: unauthorised, busy, the proxy's message), else the generic text
      const failure = err as Partial<EngineUnavailable> | null;
      return this.fallBack(failure?.upstream ? fallbackNotice(failure.code, failure.message) : fallbackNotice());
    }
    if (ticket !== this.startTicket) {
      // the mic button was pressed again while connecting
      session.close();
      if (this.session === session) this.session = null;
      return true;
    }
    this.lastContext = JSON.stringify({ context, mode: this.voice.mode() });
    const aloud = this.speaker.aloud();
    if (aloud) session.sendSpeaking(aloud.text, aloud.playedMs);
    this.streaming.set(true);
    return true;
  }

  private fallBack(notice: string): false {
    this.store.notify(notice, 'info');
    this.voice.engine.set('browser');
    return false;
  }

  /**
   * Stop the stream session. The first stop asks the server to flush (the socket stays open while it does); a stop
   * during that wait closes the socket at once. `discard`: the composer sent its message (dictate mode).
   */
  private stopSession(discard: boolean): void {
    const session = this.session;
    if (!session) return;
    if (this.finishing()) {
      this.finishing.set(false);
      session.close();
      return;
    }
    const wasStreaming = this.streaming();
    this.streaming.set(false);
    this.streamPartial.set('');
    if (!wasStreaming) {
      session.close(); // still connecting: nothing to flush
      return;
    }
    if (discard) this.stoppedBySend.add(session);
    this.finishing.set(session.stop({ discard }));
  }

  /** A session's events; a stopped session still delivers its last finals (flushed on stop) until the server closes. */
  private onStreamEvent(session: VoiceSession, e: StreamEvent): void {
    const current = this.session === session && this.streaming();
    switch (e.type) {
      case 'speech_start':
        if (current && e.utterance_id) this.speaker.userSpeaks(e.utterance_id);
        break;
      case 'partial':
        if (!current) break;
        if (e.text && e.utterance_id) this.speaker.userSaid(e.utterance_id);
        this.streamPartial.set(e.text ?? '');
        if (this.voice.mode() === 'dictate') this.live.interim(e.text ?? '', e.utterance_id); // the words appear as spoken
        break;
      case 'speech_end':
        this.saidAt = Date.now();
        this.speaker.userPauses();
        // the end of what was said: the voice agent and Whisper are on it (command mode: the voice line shows it)
        if (current && this.voice.mode() !== 'dictate') this.streamPartial.set('Working…');
        break;
      case 'agent':
        // the voice agent's view change, ahead of the transcript (the `final` then says `applied`); a session that is
        // stopping still gets it, one stopped by sending a message does not
        if (e.decision && this.voice.mode() !== 'dictate' && !this.stoppedBySend.has(session)) {
          this.apply(e.decision, { utterance: e.utterance_id });
        }
        break;
      case 'final': {
        if (current) this.streamPartial.set('');
        const opts: ApplyOptions = { stale: this.stoppedBySend.has(session), utterance: e.utterance_id };
        if (e.decision) this.apply(e.decision, { ...opts, said: e.text });
        else if (e.text?.trim()) void this.route(e.text, opts);
        else this.speaker.userDone(e.utterance_id, true);
        break;
      }
      case 'error':
        this.speaker.nobodySpeaks(); // there may be no `final` for what was said
        if (e.code !== 'engine_unavailable') this.store.notify(e.message || 'Gridwright Voice reported an error', 'error');
        break;
    }
  }

  private onStreamClosed(session: VoiceSession, info: ClosedInfo): void {
    if (this.session !== session) return;
    this.session = null;
    const wasListening = this.streaming();
    this.streaming.set(false);
    this.finishing.set(false);
    this.streamPartial.set('');
    this.speaker.nobodySpeaks();
    this.live.keep(); // partial words that never got their final stay as typed
    if (info.unavailable) {
      // the speech service went away: carry on with the browser's speech recognition
      this.voice.engine.set('browser');
      this.store.notify(fallbackNotice(), 'info');
      if (wasListening) this.startBrowser();
    } else if (info.timedOut) {
      if (!this.stoppedBySend.has(session)) this.store.notify('The last words were not recognised in time', 'error');
    } else if (!info.requested && wasListening) {
      this.store.notify(`Voice input stopped${info.reason ? ` (${info.reason})` : ''}`, 'error');
    }
  }

  private queueContext(context: ScreenContext, mode: VoiceMode): void {
    if (this.contextTimer) clearTimeout(this.contextTimer);
    this.contextTimer = setTimeout(() => {
      this.contextTimer = null;
      const json = JSON.stringify({ context, mode });
      if (json === this.lastContext || !this.session || !this.streaming()) return;
      this.lastContext = json;
      this.session.sendContext(context, mode);
    }, CONTEXT_DEBOUNCE_MS);
  }

  // ------------------------------------------------------------------ browser speech
  /**
   * The Web Speech API, in either mode: each settled phrase is routed (POST /voice/route) and carried out for the
   * mode in force when it settles, as a Gridwright Voice final would be. In dictate mode the words in progress appear in the
   * composer (LiveDraft) and the settled phrase stays there until its decision replaces or removes it; in command
   * mode they show in the voice line.
   */
  private startBrowser(): void {
    if (!hasBrowserSpeech()) {
      this.store.notify('Voice input is not available in this browser. Use Chrome or Edge.', 'error');
      return;
    }
    const dictating = () => this.voice.mode() === 'dictate';
    const input: VoiceInput = new VoiceInput({
      // with base '' and no kept segments, `text` receives exactly the words in progress
      text: (words) => {
        this.live.interim(dictating() ? words : '');
        if (!words || isEcho(words, this.speaker.recent())) return;
        this.speaker.userSpeaks(BROWSER_UTTERANCE);
        this.speaker.userSaid(BROWSER_UTTERANCE);
      },
      base: () => '',
      error: (message) => this.browserError(input, message),
      segment: (said) => {
        this.saidAt = Date.now();
        if (dictating()) this.live.hold(said); // stays in the composer while the decision is fetched
        void this.route(said, { speaking: this.speaker.recent() });
        return false; // the recogniser never writes the draft itself
      },
    });
    this.browser.set(input);
    input.toggle();
  }

  private stopBrowser(): void {
    const browser = this.browser();
    if (!browser) return;
    browser.stop();
    this.browser.set(null);
    this.live.keep(); // words still in progress stay as typed
  }

  private browserError(input: VoiceInput, message: string): void {
    this.store.notify(message, 'error');
    if (this.browser() === input) this.browser.set(null);
  }

  // ------------------------------------------------------------------ what decisions act on
  private readonly target: VoiceTarget = {
    applyActions: (actions) => (this.shown = this.store.applyActions(actions)),
    notify: (text, tone) => this.store.notify(text, tone),
    answer: (text, asked) => {
      this.voice.showReply({ asked, text });
      if (this.store.chatCollapsed()) this.store.notify(text, 'info'); // the composer, which shows it, is hidden
    },
    chatBusy: () => this.chat.streaming(),
    sendChat: (text, model) => void this.ask(text, model),
    stopListening: () => this.voice.stop(),
    cancelTurn: () => {
      // the voice, and a look at a picture, end when anything is said
      if (!this.chat.streaming()) return !!this.applying?.looked || !!this.applying?.spoke;
      this.chat.stop();
      return true;
    },
    decideApproval: (approve) => {
      const oldest = this.chat.pending()[0];
      if (!oldest) return false;
      void this.chat.decide(oldest, approve).then(() => this.readAnswer());
      return true;
    },
    setMode: (mode) => this.voice.setMode(mode),
    newChat: () => this.chat.newChat(),
    openHelp: () => this.voice.openHelp(),
    speakReplies: (on) => this.voice.setReplies(on),
    repeatReply: () => this.speaker.repeat(),
    dictate: (text) => {
      const applying = this.applying;
      if (applying) applying.typed = true;
      this.live.settle(text, applying?.phrase ?? text, applying?.utterance); // replaces the phrase's live words
    },
  };
}

/** `crypto.randomUUID` needs https or localhost. */
function newSessionId(): string {
  return globalThis.crypto?.randomUUID?.() ?? `tab-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

/** Same origin: ws:// on http, wss:// on https. */
function streamUrl(): string {
  return `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}${API}/voice/stream`;
}
