import { HttpClient } from '@angular/common/http';
import { signal } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { NEVER, Observable, Subject, of, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiService } from '../../core/api.service';
import { ChatService } from '../../core/chat.service';
import type { ChatMessage, PendingAction, ScreenContext, UiAction, VoiceDecision } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';
import { ClosedInfo, EngineUnavailable, SessionOptions, StreamEvent } from './gridwright-voice-session';
import type { Playing } from './speaker';
import { GRID_VOICE_SESSION, STALE_AFTER_SEND_MS, VOICE_OUTPUT, VoiceSession } from './voice-controller';
import { QUESTION_MS, REPLY_MS, VoiceService, VoiceStatus } from './voice.service';

/** A Gridwright Voice stream session the test drives (events in, stop/close observed). */
class FakeSession implements VoiceSession {
  static all: FakeSession[] = [];
  readonly stopped: { discard?: boolean }[] = [];
  readonly speaking: (string | null)[] = [];
  closed = 0;
  openError: Error | null = null;

  constructor(readonly opts: SessionOptions) {
    FakeSession.all.push(this);
  }
  async open(): Promise<void> {
    if (this.openError) throw this.openError;
  }
  sendContext(): void {}
  sendSpeaking(text: string | null): void {
    this.speaking.push(text);
  }
  stop(opts: { discard?: boolean } = {}): boolean {
    this.stopped.push(opts);
    return true; // the server closes later
  }
  close(): void {
    this.closed++;
  }
  emit(e: StreamEvent): void {
    this.opts.onEvent(e);
  }
  serverClose(info: Partial<ClosedInfo> = {}): void {
    this.opts.onClosed({ code: 1000, reason: '', unavailable: false, requested: true, timedOut: false, ...info });
  }
}

/** The Web Speech API, driven by the test (hear). */
class FakeRecognition {
  static last: FakeRecognition | null = null;
  lang = '';
  continuous = false;
  interimResults = false;
  maxAlternatives = 1;
  onresult: ((e: unknown) => void) | null = null;
  onerror: ((e: unknown) => void) | null = null;
  onend: (() => void) | null = null;
  started = 0;
  aborted = 0;

  constructor() {
    FakeRecognition.last = this;
  }
  start(): void {
    this.started++;
  }
  abort(): void {
    this.aborted++;
  }
  hear(transcript: string, isFinal = true): void {
    this.onresult?.({ resultIndex: 0, results: [{ 0: { transcript }, isFinal }] });
  }
}

const GRID_VOICE: VoiceStatus = { engine: 'gridwright-voice', configured: true, reachable: true, language: 'en', model: 'base' };
const BROWSER: VoiceStatus = { engine: 'browser', configured: false, reachable: false };
const chat = (text: string): VoiceDecision => ({ kind: 'chat', tier: 3, text, normalised: text, chat_text: text, model: null });
const ui = (text: string, say: string): VoiceDecision => ({ kind: 'ui', text, actions: [{ type: 'zoom', zoom: 'in' }], say });
const control = (text: string, c: VoiceDecision['control']): VoiceDecision => ({ kind: 'control', text, control: c });
/** A router like the catalogue's for the phrases these tests say. */
const catalogue = (body: { text: string }): Observable<VoiceDecision> => {
  const t = body.text.toLowerCase().replace(/[.!?]$/, '');
  if (t === 'dictation off' || t === 'stop dictation') return of(control(body.text, 'dictate_off'));
  if (t === 'stop listening' || t === 'mic off') return of(control(body.text, 'stop'));
  if (t === 'zoom in') return of(ui(body.text, 'Zoom in'));
  return of(chat(body.text));
};
const flush = async () => {
  for (let i = 0; i < 12; i++) await Promise.resolve();
};
/** What POST /voice/route gets. */
interface Routed {
  text: string;
  context: ScreenContext;
  session_id: string;
  mode: string;
  speaking?: string;
}
/** What was read aloud, and what happened to it. */
class FakeVoice {
  readonly said: { text: string; log: string[]; finish: () => void }[] = [];
  readonly say = (text: string, heard: () => void): Playing => {
    const log: string[] = [];
    let finish!: () => void;
    const over = new Promise<void>((resolve) => (finish = resolve));
    this.said.push({ text, log, finish });
    heard();
    return {
      over, played: () => 0, volume: (v) => log.push(`volume ${v}`), pause: () => log.push('pause'), resume: () => log.push('resume'),
      stop: () => log.push('stop'),
    };
  };
  get texts(): string[] {
    return this.said.map((s) => s.text);
  }
}
const message = (role: 'user' | 'assistant', content: string): ChatMessage =>
  ({ id: content, role, content, created_at: '', steps: [], actions: [], suggestions: [] });
/** An answer of the router that comes when the test says so. */
function held(): { answer: Observable<VoiceDecision>; give: (d: VoiceDecision) => Promise<void> } {
  const answer = new Subject<VoiceDecision>();
  return {
    answer,
    give: async (d) => {
      answer.next(d);
      answer.complete();
      await flush();
    },
  };
}

describe('VoiceController (docs/voice-control.md §3, §7.1)', () => {
  let status: VoiceStatus;
  let router: (body: { text: string }) => Observable<VoiceDecision>;
  let routed: string[];
  let bodies: Routed[];
  /** What POST /voice/look got, and its answer. */
  let pictures: (Routed & { look: string; image: string | null })[];
  let seen: Observable<VoiceDecision>;
  /** What POST /voice/gist got; its answer is the text with "Gist: " in front. */
  let gists: string[];
  let aloud: FakeVoice;
  let makeSession: (o: SessionOptions) => FakeSession;
  const composer = { text: '', draft: () => composer.text, setDraft: (t: string) => (composer.text = t), addFiles: () => undefined };
  const chatService = {
    threadId: signal<string | null>('t1'),
    streaming: signal(false),
    pending: signal<PendingAction[]>([]),
    messages: signal<ChatMessage[]>([]),
    send: vi.fn(async (): Promise<void> => undefined),
    loadThreads: vi.fn(async () => undefined),
    stop: vi.fn(),
    decide: vi.fn(async (): Promise<void> => undefined),
    newChat: vi.fn(),
  };

  function setup(opts: { status: VoiceStatus; mode?: 'command' | 'dictate' }) {
    status = { ...opts.status };
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({
      providers: [
        { provide: ApiService, useValue: {} },
        {
          provide: HttpClient,
          useValue: {
            get: () => of(status),
            post: (url: string, body: Routed & { look: string; image: string | null }) => {
              if (url.endsWith('/voice/look')) {
                pictures.push(body);
                return seen;
              }
              if (url.endsWith('/voice/gist')) {
                gists.push(body.text);
                return of({ speak: `Gist: ${body.text}` });
              }
              routed.push(body.text);
              bodies.push(body);
              return router(body);
            },
          },
        },
        { provide: ChatService, useValue: chatService },
        { provide: GRID_VOICE_SESSION, useValue: async (o: SessionOptions) => makeSession(o) },
        { provide: VOICE_OUTPUT, useValue: aloud.say },
      ],
    });
    const voice = TestBed.inject(VoiceService);
    const store = TestBed.inject(WorkspaceStore);
    const commands: unknown[] = []; // ui actions carried out (zoom goes through the map command channel)
    store.mapCommands.subscribe((c) => commands.push(c));
    voice.setMode(opts.mode ?? 'command');
    voice.attach(composer);
    return { voice, store, commands };
  }

  beforeEach(() => {
    globalThis.localStorage?.clear();
    vi.stubGlobal('SpeechRecognition', FakeRecognition);
    // canStream(): a WebSocket (jsdom has one) and getUserMedia; the fake session never asks for the microphone
    Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia: () => Promise.reject(new Error('no mic in tests')) }, configurable: true });
    FakeSession.all = [];
    FakeRecognition.last = null;
    composer.text = '';
    routed = [];
    bodies = [];
    pictures = [];
    gists = [];
    aloud = new FakeVoice();
    router = catalogue;
    makeSession = (o) => new FakeSession(o);
    chatService.pending.set([]);
    chatService.messages.set([]);
    chatService.streaming.set(false);
    vi.clearAllMocks();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  describe('Gridwright Voice: stop and flush (F4)', () => {
    it('after stop the stream is finishing; a final arriving meanwhile is carried out; the server close ends it', async () => {
      const { voice, store, commands } = setup({ status: GRID_VOICE });
      await voice.start();
      expect(voice.engine()).toBe('gridwright-voice');
      expect(voice.listening()).toBe(true);
      const session = FakeSession.all[0];
      voice.stop();
      expect(session.stopped).toEqual([{ discard: false }]);
      expect(voice.listening()).toBe(false);
      expect(voice.finishing()).toBe(true);
      session.emit({ type: 'partial', text: 'zoom' }); // after stop: not shown
      expect(voice.partial()).toBe('');
      session.emit({ type: 'final', text: 'zoom in', decision: ui('zoom in', 'Zoom in') });
      expect(store.toast()).toEqual({ text: 'Zoom in', tone: 'success' });
      expect(voice.recognised()).toBe('Zoom in');
      expect(commands).toEqual([{ kind: 'zoom', step: 1 }]);
      session.serverClose();
      expect(voice.finishing()).toBe(false);
      expect(session.closed).toBe(0);
    });

    it('a second stop (the mic button) during the wait closes at once; a timed-out wait is reported', async () => {
      const { voice, store } = setup({ status: GRID_VOICE });
      await voice.start();
      const first = FakeSession.all[0];
      voice.toggle(); // stop
      expect(voice.finishing()).toBe(true);
      voice.toggle(); // again: give the last words up
      expect(first.closed).toBe(1);
      expect(voice.finishing()).toBe(false);
      first.serverClose();
      expect(store.toast()).toBeNull();

      await voice.start();
      const second = FakeSession.all[1];
      voice.stop();
      second.serverClose({ timedOut: true });
      expect(store.toast()).toEqual({ text: 'The last words were not recognised in time', tone: 'error' });
      expect(voice.finishing()).toBe(false);
    });

    it('a low-confidence final (none with say) only shows a toast', async () => {
      const { voice, store } = setup({ status: GRID_VOICE });
      chatService.pending.set([{ id: 'a1' } as PendingAction]);
      await voice.start();
      FakeSession.all[0].emit({
        type: 'final', text: 'yes',
        decision: { kind: 'none', text: 'yes', say: 'Did you say "yes"?', low_confidence: true, control: 'confirm', command_id: 'control.confirm' },
      });
      expect(store.toast()).toEqual({ text: 'Did you say "yes"?', tone: 'info' });
      expect(chatService.decide).not.toHaveBeenCalled();
      expect(voice.recognised()).toBeNull();
    });
  });

  describe('dictate mode and a sent message (F7)', () => {
    it('Gridwright Voice: a send resets and stops; finals of that session are discarded, its controls still act', async () => {
      const { voice, store, commands } = setup({ status: GRID_VOICE, mode: 'dictate' });
      await voice.start();
      const session = FakeSession.all[0];
      session.emit({ type: 'partial', utterance_id: 'u1', text: 'hello' });
      expect(composer.text).toBe('hello'); // the words appear in the composer as they are spoken
      expect(voice.partial()).toBe(''); // and not in the voice line
      session.emit({ type: 'partial', utterance_id: 'u1', text: 'hello wor' });
      session.emit({ type: 'final', utterance_id: 'u1', text: 'hello world', decision: chat('hello world') });
      expect(composer.text).toBe('hello world'); // the final replaces its partial words
      session.emit({ type: 'final', utterance_id: 'u2', text: 'zoom in', decision: ui('zoom in', 'Zoom in') }); // no partials
      expect(composer.text).toBe('hello world zoom in'); // dictate mode types, it does not act
      expect(commands).toEqual([]);
      session.emit({ type: 'partial', utterance_id: 'u3', text: 'and the' });
      expect(composer.text).toBe('hello world zoom in and the');
      // the composer sends what is shown: emit, messageSent(), then the draft is emptied
      voice.messageSent();
      composer.setDraft('');
      expect(session.stopped).toEqual([{ discard: true }]);
      expect(voice.listening()).toBe(false);
      expect(voice.finishing()).toBe(true);
      session.emit({ type: 'partial', utterance_id: 'u3', text: 'and the last' }); // after the send: ignored
      expect(composer.text).toBe('');
      session.emit({ type: 'final', utterance_id: 'u3', text: 'and the last words', decision: chat('and the last words') });
      session.emit({ type: 'final', text: 'and more', decision: ui('and more', 'x') });
      expect(composer.text).toBe(''); // stale: said before the send
      session.emit({ type: 'final', text: 'stop listening', decision: control('stop listening', 'stop') });
      expect(session.closed).toBe(1); // "stop listening" during the wait closes at once
      session.serverClose({ timedOut: true });
      expect(store.toast()).toBeNull(); // nothing lost that was wanted
    });

    it('browser engine: every final is routed; dictate_off and stop act, everything else is typed, a failed route types', async () => {
      const { voice, commands } = setup({ status: BROWSER, mode: 'dictate' });
      await voice.start();
      expect(voice.engine()).toBe('browser');
      expect(voice.listening()).toBe(true);
      const rec = FakeRecognition.last!;
      rec.hear('zoom', false);
      expect(composer.text).toBe('zoom'); // in progress: in the composer as it is spoken
      expect(voice.partial()).toBe(''); // not in the voice line
      rec.hear('Zoom in.');
      expect(composer.text).toBe('Zoom in.'); // settled: stays while /voice/route answers
      await flush();
      expect(composer.text).toBe('Zoom in.'); // typed, not carried out
      expect(commands).toEqual([]);
      rec.hear('dictation', false);
      expect(composer.text).toBe('Zoom in. dictation');
      rec.hear('dictation off');
      expect(composer.text).toBe('Zoom in. dictation off');
      await flush();
      expect(voice.mode()).toBe('command');
      expect(composer.text).toBe('Zoom in.'); // the control's words are removed
      expect(voice.listening()).toBe(true); // the same recogniser goes on in command mode
      expect(FakeRecognition.last).toBe(rec);
      rec.hear('zoom', false);
      expect(composer.text).toBe('Zoom in.'); // command mode: the voice line, not the composer
      expect(voice.partial()).toBe('zoom');
      rec.hear('zoom in');
      await flush();
      expect(commands).toEqual([{ kind: 'zoom', step: 1 }]); // command mode: carried out, not typed
      expect(composer.text).toBe('Zoom in.');
      voice.setMode('dictate');
      router = () => throwError(() => new Error('500'));
      rec.hear('plain words');
      await flush();
      expect(composer.text).toBe('Zoom in. plain words'); // no router: still typed
      router = catalogue;
      rec.hear('stop listening');
      expect(composer.text).toBe('Zoom in. plain words stop listening');
      await flush();
      expect(composer.text).toBe('Zoom in. plain words'); // removed again
      expect(voice.listening()).toBe(false);
      expect(rec.aborted).toBe(1);
      expect(voice.recognised()).toBe('Stopped listening');
      expect(routed).toEqual(['Zoom in.', 'dictation off', 'zoom in', 'plain words', 'stop listening']);
    });

    it('browser engine: a final whose route was in flight at the send is dropped (1.5 s after a send)', async () => {
      let now = 1_000_000;
      vi.spyOn(Date, 'now').mockImplementation(() => now);
      const { voice } = setup({ status: BROWSER, mode: 'dictate' });
      await voice.start();
      const rec = FakeRecognition.last!;
      let answer = null as ((d: VoiceDecision) => void) | null;
      router = () => new Observable<VoiceDecision>((sub) => {
        answer = (d) => {
          sub.next(d);
          sub.complete();
        };
      });
      rec.hear('the last words');
      await flush();
      expect(answer).not.toBeNull();
      expect(composer.text).toBe('the last words'); // shown (and so part of the message that is sent)
      voice.messageSent(); // Enter while /voice/route is in flight
      composer.setDraft('');
      expect(voice.listening()).toBe(false);
      now += 400;
      answer!(chat('the last words'));
      await flush();
      expect(composer.text).toBe(''); // not typed into the emptied composer
      // a sentence routed after the window is typed again
      now += STALE_AFTER_SEND_MS;
      router = catalogue;
      await voice.start();
      FakeRecognition.last!.hear('new words');
      await flush();
      expect(composer.text).toBe('new words');
    });

    it('the mode button: words in progress leave the composer when dictation is switched off', async () => {
      const { voice } = setup({ status: BROWSER, mode: 'dictate' });
      await voice.start();
      const rec = FakeRecognition.last!;
      composer.setDraft('Note:');
      rec.hear('hello', false);
      expect(composer.text).toBe('Note: hello');
      voice.setMode('command');
      expect(composer.text).toBe('Note:');
      expect(voice.partial()).toBe('hello');
      voice.setMode('dictate');
      rec.hear('hello world', false);
      expect(composer.text).toBe('Note: hello world');
      voice.stop(); // words still in progress stay as typed
      expect(composer.text).toBe('Note: hello world');
    });
  });

  describe('drawing by voice (docs/voice-agent.md §8)', () => {
    const asks = (question: string, ask: 'confirm' | 'answer' = 'confirm'): VoiceDecision =>
      ({ kind: 'none', tier: 4, text: 'x', say: question, ask, question });
    const settled = (say: string): VoiceDecision => ({ kind: 'none', tier: 4, text: 'x', say, ask: null, question: null });

    it('the stream and the routes name the same browser tab, so that "then two lines" goes on', async () => {
      const { voice } = setup({ status: GRID_VOICE });
      await voice.start();
      const session = FakeSession.all[0];
      const tab = session.opts.start.session_id;
      expect(tab).toMatch(/^[\w-]{8,64}$/);
      voice.stop();
      session.serverClose();
      await voice.start(); // the microphone off and on again
      expect(FakeSession.all[1].opts.start.session_id).toBe(tab);
      await voice.answer('yes');
      expect(bodies.map((b) => [b.text, b.session_id, b.mode])).toEqual([['yes', tab, 'command']]);
    });

    it('browser engine: a sentence waits for the one before and is sent with the screen that one left', async () => {
      const { voice, store } = setup({ status: BROWSER });
      vi.spyOn(store, 'focusFeeder').mockImplementation(async (code) => store.setActiveFeeder(code));
      await voice.start();
      const first = held();
      router = () => first.answer;
      FakeRecognition.last!.hear('open the riverside feeder');
      FakeRecognition.last!.hear('add a line');
      await flush();
      expect(routed).toEqual(['open the riverside feeder']);
      router = catalogue;
      await first.give({ kind: 'ui', text: 'x', actions: [{ type: 'focus_feeder', feeder: 'F1' }], say: 'Riverside' });
      expect(routed).toEqual(['open the riverside feeder', 'add a line']);
      expect(bodies.map((b) => b.context.active_feeder)).toEqual([undefined, 'F1']);
    });

    it('a sentence that fails or gets no answer does not hold up the next; the assistant is not asked to do it again', async () => {
      const { voice, store, commands } = setup({ status: BROWSER });
      await voice.start();
      vi.useFakeTimers();
      try {
        router = () => NEVER;
        FakeRecognition.last!.hear('add a line');
        await vi.advanceTimersByTimeAsync(44_000);
        FakeRecognition.last!.hear('zoom in');
        router = catalogue;
        expect(store.toast()).toBeNull();
        await vi.advanceTimersByTimeAsync(2_000);
        expect(chatService.send).not.toHaveBeenCalled();
        expect(commands).toEqual([{ kind: 'zoom', step: 1 }]);
        vi.spyOn(store, 'applyActions').mockImplementationOnce(() => {
          throw new Error('broken');
        });
        await expect(voice.answer('yes')).resolves.toBeUndefined(); // "yes" goes to the chat router here
        router = () => throwError(() => new Error('500'));
        FakeRecognition.last!.hear('how many feeders are there');
        await vi.advanceTimersByTimeAsync(1);
        expect(chatService.send).toHaveBeenLastCalledWith('how many feeders are there', [], { model: null });
      } finally {
        vi.useRealTimers();
      }
    });

    it('the open question is shown until a decision says otherwise', async () => {
      const { voice, store } = setup({ status: GRID_VOICE });
      await voice.start();
      const session = FakeSession.all[0];
      session.emit({ type: 'final', text: 'remove TR 7', decision: asks('Remove TR 7 with load LD 1?') });
      expect(voice.question()).toEqual({ text: 'Remove TR 7 with load LD 1?', confirm: true });
      expect(store.toast()).toEqual({ text: 'Remove TR 7 with load LD 1?', tone: 'info' });
      // a look around leaves it open: the decision carries it along
      session.emit({ type: 'final', text: 'zoom in', decision: { ...ui('zoom in', 'Zoom in'), ask: 'confirm', question: 'Remove TR 7 with load LD 1?' } });
      expect(voice.question()?.confirm).toBe(true);
      session.emit({ type: 'final', text: 'no', decision: settled('Okay, left as it is') });
      expect(voice.question()).toBeNull();
      session.emit({ type: 'final', text: 'add a transformer', decision: asks('How many kVA?', 'answer') });
      expect(voice.question()).toEqual({ text: 'How many kVA?', confirm: false });
      voice.setMode('dictate'); // dictated words are no answer
      session.emit({ type: 'final', text: 'hello', decision: { ...chat('hello'), ask: null, question: null } });
      expect(voice.question()?.text).toBe('How many kVA?');
    });

    it('a question goes away after the time the server keeps it, counted from when it was asked', async () => {
      const { voice } = setup({ status: GRID_VOICE });
      vi.useFakeTimers();
      try {
        voice.asks({ ask: 'confirm', question: 'Remove TR 7?' });
        await vi.advanceTimersByTimeAsync(QUESTION_MS - 1000);
        voice.asks({ ask: 'confirm', question: 'Remove TR 7?' }); // still the same one
        expect(voice.question()).not.toBeNull();
        await vi.advanceTimersByTimeAsync(1000);
        expect(voice.question()).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    });

    it('the Yes button answers in either mode, once, and with the microphone off', async () => {
      const { voice, store } = setup({ status: GRID_VOICE, mode: 'dictate' });
      vi.spyOn(store, 'applyActions').mockResolvedValue();
      voice.asks({ ask: 'confirm', question: 'Remove TR 7?' });
      const answer = held();
      router = () => answer.answer;
      const done = voice.answer('yes');
      expect(voice.question()).toBeNull(); // a second click has nothing to press
      await vi.waitFor(() => expect(routed).toEqual(['yes']));
      expect(bodies[0].mode).toBe('command');
      await answer.give({ kind: 'ui', tier: 4, text: 'yes', actions: [{ type: 'network_changed', feeder: 'F1', ids: [] }], say: 'Removed TR 7', question: null });
      await done;
      expect(store.toast()).toEqual({ text: 'Removed TR 7', tone: 'success' });
      expect(composer.text).toBe(''); // not typed
    });

    it('a button never approves something else when its question is no longer open', async () => {
      const { voice, store } = setup({ status: GRID_VOICE });
      chatService.pending.set([{ id: 'a1' } as PendingAction]);
      router = (body) => of(control(body.text, 'confirm')); // the server has forgotten the question
      await voice.answer('yes');
      expect(chatService.decide).not.toHaveBeenCalled();
      expect(store.toast()?.text).toBe('That question is no longer open. Say again what you want');
    });

    it('browser engine: dictated words are marked as such', async () => {
      const { voice } = setup({ status: BROWSER, mode: 'dictate' });
      await voice.start();
      FakeRecognition.last!.hear('add a line');
      await flush();
      expect(bodies.map((b) => b.mode)).toEqual(['dictate']);
      expect(composer.text).toBe('add a line');
    });

    it('a sentence is carried out in the mode it was said in', async () => {
      const { voice, store } = setup({ status: BROWSER, mode: 'dictate' });
      await voice.start();
      const slow = held();
      router = () => slow.answer;
      FakeRecognition.last!.hear('hello there');
      await flush();
      voice.setMode('command'); // while /voice/route is in flight
      await slow.give(chat('hello there'));
      expect(composer.text).toBe('hello there');
      expect(chatService.send).not.toHaveBeenCalled();
      expect(store.toast()).toBeNull();
    });
  });

  describe('questions and pictures (docs/voice-agent.md §8)', () => {
    const JPEG = 'data:image/jpeg;base64,AAAA';
    const canvas = { toDataURL: () => JPEG } as unknown as HTMLCanvasElement;
    const none = (text: string, over: Partial<VoiceDecision> = {}): VoiceDecision =>
      ({ kind: 'none', tier: 4, text, say: null, ask: null, question: null, ...over });
    const answer = (text: string, say: string) => none(text, { say, is_answer: true });
    const AROUND = 'what is around this feeder';
    const SEEN = 'It runs along a road with houses on both sides.';

    async function listening() {
      const all = setup({ status: GRID_VOICE });
      await all.voice.start();
      const session = FakeSession.all[0];
      const say = (text: string, decision: VoiceDecision) => session.emit({ type: 'final', text, decision });
      all.store.pictures.geo = async () => canvas;
      return { ...all, session, say };
    }

    it('an answer stays until something else is said, or a minute', async () => {
      const { voice, store, say, session } = await listening();
      vi.useFakeTimers();
      try {
        say('how many fuses are there', answer('how many fuses are there', '3 fuses'));
        expect(voice.reply()).toEqual({ asked: 'how many fuses are there', text: '3 fuses' });
        expect(store.toast()).toBeNull();
        say('uh', none('uh'));
        expect(voice.reply()).not.toBeNull();
        session.emit({ type: 'agent', decision: ui('', 'Zoom in') }); // the next words, before they are written down
        expect(voice.reply()).toBeNull();
        say('what is this', answer('what is this', 'Fuse F-2'));
        await vi.advanceTimersByTimeAsync(REPLY_MS);
        expect(voice.reply()).toBeNull();
        store.toggleChat(); // the composer is hidden: said in a notice too
        say('what is this', answer('what is this', 'Fuse F-2'));
        expect(store.toast()).toEqual({ text: 'Fuse F-2', tone: 'info' });
      } finally {
        vi.useRealTimers();
      }
    });

    it('a picture is sent once what was asked for is on screen, and its answer is shown', async () => {
      const { voice, store, say, session } = await listening();
      const loading = new Subject<void>();
      vi.spyOn(store, 'applyActions').mockImplementation(async () => {
        await new Promise<void>((resolve) => loading.subscribe({ complete: resolve }));
        store.setActiveFeeder('F1');
      });
      const reply = held();
      seen = reply.answer;
      const show: UiAction[] = [{ type: 'focus_feeder', feeder: 'F1' }];
      session.emit({ type: 'agent', decision: { kind: 'ui', tier: 4, text: '', actions: show, say: 'Riverside' } });
      say('open riverside and tell me what is around', { ...none('open riverside and tell me what is around'), kind: 'ui', actions: show, applied: true, look: 'p1' });
      await flush();
      expect(voice.looking()).toBe('screen');
      expect(pictures).toEqual([]); // the feeder is still loading
      loading.complete();
      await vi.waitFor(() => expect(pictures).toHaveLength(1));
      const { context, ...sent } = pictures[0];
      expect(sent).toEqual({ look: 'p1', image: JPEG, thread_id: 't1', session_id: session.opts.start.session_id });
      expect(context.active_feeder).toBe('F1');
      await reply.give(answer(AROUND, SEEN));
      expect(voice.looking()).toBeNull();
      expect(voice.reply()).toEqual({ asked: AROUND, text: SEEN });
    });

    it('something else said in the meantime ends it, a cough does not', async () => {
      const { voice, store, say } = await listening();
      const reply = held();
      seen = reply.answer;
      say(AROUND, none(AROUND, { look: 'p1' }));
      await vi.waitFor(() => expect(pictures).toHaveLength(1));
      say('uh', none('uh'));
      expect(voice.looking()).toBe('screen');
      say('zoom in', ui('zoom in', 'Zoom in'));
      expect(voice.looking()).toBeNull();
      await reply.give(answer(AROUND, SEEN));
      expect(voice.reply()).toBeNull();
      say(AROUND, none(AROUND, { look: 'p2' }));
      say('cancel', control('cancel', 'cancel'));
      expect(voice.looking()).toBeNull();
      expect(voice.recognised()).toBe('Cancelled');
      expect(store.toast()?.text).toBe('Zoom in'); // not "Nothing is running to cancel"
      await flush();
      expect(pictures).toHaveLength(1); // no picture is sent any more
    });

    it('without a picture the voice agent is told so, and a server that fails is reported', async () => {
      const { voice, store, say } = await listening();
      store.pictures.geo = async () => Promise.reject(new Error('the map is gone'));
      vi.spyOn(console, 'warn').mockImplementation(() => undefined);
      seen = throwError(() => new Error('500'));
      say(AROUND, none(AROUND, { look: 'p1' }));
      await vi.waitFor(() => expect(store.toast()).toEqual({ text: 'The picture could not be looked at. Ask again', tone: 'error' }));
      expect(pictures.map((p) => p.image)).toEqual([null]);
      expect(voice.looking()).toBeNull();
    });

    it('what the user shows to the camera is sent once the camera is on, and marked as sent', async () => {
      const { voice, store, say } = await listening();
      store.camera.set('off');
      const lens = { picture: vi.fn(async (_until?: number) => 'data:plate' as string | null), sent: vi.fn(), read: vi.fn() };
      const plate = 'turn on the camera and tell me what this plate says';
      seen = of(answer(plate, 'It is a 250 kVA transformer.'));
      const on: UiAction[] = [{ type: 'open_panel', panel: 'camera' }];
      say(plate, { ...none(plate, { look: 'p1' }), kind: 'ui', actions: on, look_at: 'camera' });
      await flush();
      expect([store.camera(), voice.looking()]).toEqual(['starting', 'camera']);
      expect(pictures).toEqual([]);
      store.lens = lens;
      store.camera.set('on');
      await vi.waitFor(() => expect(voice.reply()).toEqual({ asked: plate, text: 'It is a 250 kVA transformer.' }));
      expect(pictures.map((p) => p.image)).toEqual(['data:plate']);
      expect(pictures[0].context.camera).toBe('on');
      expect(lens.picture).toHaveBeenCalledWith(undefined);
      expect(lens.sent).toHaveBeenCalledWith('data:plate');
      // said something else before the picture was taken: it stays here
      let take!: (image: string) => void;
      lens.picture.mockImplementation(() => new Promise((resolve) => (take = resolve)));
      say(plate, none(plate, { look: 'p2', look_at: 'camera' }));
      await flush();
      say('zoom in', ui('zoom in', 'Zoom in'));
      take('data:late');
      await flush();
      expect([pictures.length, lens.sent.mock.calls.length]).toEqual([1, 1]);
    });

    it('a clip is of the seconds before the words ended', async () => {
      const { store, say, session } = await listening();
      const lens = { picture: vi.fn(async (_until?: number) => 'data:clip'), sent: vi.fn(), read: vi.fn() };
      store.lens = lens;
      store.camera.set('on');
      seen = of(answer('what is there', 'A school'));
      const before = Date.now();
      session.emit({ type: 'speech_end', utterance_id: 'u1' });
      const ended = Date.now();
      await new Promise((resolve) => setTimeout(resolve, 30)); // the voice agent takes its time
      say('what is there', none('what is there', { look: 'p1', look_at: 'clip' }));
      await vi.waitFor(() => expect(pictures).toHaveLength(1));
      const until = lens.picture.mock.calls[0][0]!;
      expect(until).toBeGreaterThanOrEqual(before);
      expect(until).toBeLessThanOrEqual(ended);
    });

    it('a camera that does not go on gives no picture, and the voice agent is told so', async () => {
      const { store, say } = await listening();
      store.camera.set('off');
      seen = of(none('what does it say', { say: 'The camera gave no picture. Turn it on and ask again' }));
      say('what does it say', none('what does it say', { look: 'p1', look_at: 'camera' }));
      await vi.waitFor(() => expect(store.toast()?.text).toContain('The camera gave no picture'));
      expect(pictures.map((p) => p.image)).toEqual([null]);
    });
  });

  describe('spoken replies (docs/voice-agent.md §9)', () => {
    const TALKS: VoiceStatus = { ...GRID_VOICE, replies: true };
    const answer = (say: string): VoiceDecision => ({ kind: 'none', text: 'how long is it', say, is_answer: true, speak: say });
    /** One utterance on the stream, from its beginning to its decision. */
    const says = (session: FakeSession, id: string, decision: VoiceDecision, text = decision.text) => {
      session.emit({ type: 'speech_start', utterance_id: id });
      session.emit({ type: 'speech_end', utterance_id: id });
      session.emit({ type: 'final', utterance_id: id, text, decision });
    };

    it('reads what a decision has to say, and the server hears of it', async () => {
      const { voice } = setup({ status: TALKS });
      await voice.start();
      const session = FakeSession.all[0];
      expect(session.opts.start.replies).toBe(true);
      says(session, 'u1', answer('It has 840 metres.'));
      expect(aloud.texts).toEqual(['It has 840 metres.']);
      expect(voice.speaking()).toBe(true);
      expect(session.speaking).toEqual(['It has 840 metres.']);
      aloud.said[0].finish();
      await flush();
      expect(voice.speaking()).toBe(false);
      expect(session.speaking).toEqual(['It has 840 metres.', null]);
      says(session, 'u2', ui('zoom in', 'Zooming in')); // what is seen is not said
      expect(aloud.texts.length).toBe(1);
    });

    it('talking interrupts it: noise lets it go on, a command ends it, "stop" is not for a chat turn', async () => {
      const { voice, store } = setup({ status: TALKS });
      await voice.start();
      const session = FakeSession.all[0];
      says(session, 'u1', answer('A long answer.'));
      const voiced = aloud.said[0];
      says(session, 'u2', { kind: 'none', text: '' }, ''); // its own echo, or a cough
      expect(voiced.log).toEqual(['volume 0.2', 'pause', 'volume 1', 'resume']);
      session.emit({ type: 'speech_start', utterance_id: 'u3' });
      session.emit({ type: 'partial', utterance_id: 'u3', text: 'stop' });
      expect(voiced.log.at(-1)).toBe('pause');
      session.emit({ type: 'final', utterance_id: 'u3', text: 'stop', decision: control('stop', 'cancel') });
      expect(voiced.log.at(-1)).toBe('stop');
      expect(voice.speaking()).toBe(false);
      expect(store.toast()?.text ?? '').not.toContain('Nothing is running');
      expect(voice.recognised()).toBe('Cancelled');
      session.emit({ type: 'final', utterance_id: 'u4', text: 'stop', decision: control('stop', 'cancel') });
      expect(store.toast()?.text).toContain('Nothing is running');
    });

    it('is switched off and on in words and with the button, and the choice is kept', async () => {
      const { voice } = setup({ status: TALKS });
      await voice.start();
      const session = FakeSession.all[0];
      says(session, 'u1', answer('First.'));
      says(session, 'u2', control('be quiet', 'speak_off'));
      expect(aloud.said[0].log.at(-1)).toBe('stop');
      expect(voice.replies()).toBe(false);
      expect(localStorage.getItem('gridplan.voiceReplies')).toBe('off');
      says(session, 'u3', answer('Second.'));
      expect(aloud.texts).toEqual(['First.']);
      expect(voice.reply()?.text).toBe('Second.'); // it is on screen
      says(session, 'u4', control('what did you say', 'repeat')); // asked for: read all the same
      expect(aloud.texts).toEqual(['First.', 'Second.']);
      says(session, 'u5', { ...control('talk to me', 'speak_on'), speak: 'I answer aloud now.' });
      expect(aloud.texts.at(-1)).toBe('I answer aloud now.');
      voice.setReplies(false);
      expect(aloud.said.at(-1)?.log.at(-1)).toBe('stop');
      expect(setup({ status: TALKS }).voice.replies()).toBe(false);
    });

    it('the microphone off, or a message sent, ends it; the last words are still answered', async () => {
      const { voice } = setup({ status: TALKS });
      await voice.start();
      const session = FakeSession.all[0];
      says(session, 'u1', answer('First.'));
      voice.messageSent();
      expect(aloud.said[0].log.at(-1)).toBe('stop');
      says(session, 'u2', answer('Second.'));
      session.emit({ type: 'speech_start', utterance_id: 'u3' });
      voice.stop();
      expect(aloud.said[1].log.at(-1)).toBe('stop');
      session.emit({ type: 'final', utterance_id: 'u3', text: 'how long is it', decision: answer('Third.') });
      expect(aloud.texts).toEqual(['First.', 'Second.', 'Third.']);
    });

    it('a stream that breaks, or an error in the place of words, does not leave the voice waiting', async () => {
      const { voice } = setup({ status: TALKS });
      await voice.start();
      const session = FakeSession.all[0];
      says(session, 'u1', answer('A long answer.'));
      session.emit({ type: 'speech_start', utterance_id: 'u2' });
      session.emit({ type: 'speech_end', utterance_id: 'u2' });
      expect(aloud.said[0].log.at(-1)).toBe('pause');
      session.emit({ type: 'error', code: 'engine_failed', message: 'no transcript' });
      expect(aloud.said[0].log.at(-1)).toBe('resume');
      session.emit({ type: 'speech_start', utterance_id: 'u3' });
      session.emit({ type: 'partial', utterance_id: 'u3', text: 'and' });
      expect(aloud.said[0].log.at(-1)).toBe('pause');
      session.serverClose({ requested: false });
      expect(aloud.said[0].log.at(-1)).toBe('resume');
    });

    it('reads the gist of a chat answer that was asked for by voice, and asks for the approval it needs', async () => {
      const { voice } = setup({ status: TALKS });
      await voice.start();
      const session = FakeSession.all[0];
      chatService.send.mockImplementationOnce(async () => chatService.messages.set([message('user', 'plan'), message('assistant', 'Planned.')]));
      says(session, 'u1', { ...chat('plan it'), speak: 'One moment.' });
      expect(aloud.texts).toEqual(['One moment.']);
      await flush();
      expect(gists).toEqual(['Planned.']);
      expect(aloud.texts).toEqual(['One moment.', 'Gist: Planned.']);

      chatService.send.mockImplementationOnce(async () => {
        chatService.messages.update((m) => [...m, message('assistant', 'Delete it?')]);
        chatService.pending.set([{ id: 'a1', tool: 'delete_feeder', arguments: {}, description: 'Delete the feeder' }]);
      });
      says(session, 'u2', chat('delete the feeder'));
      await flush();
      expect(gists[1]).toBe('Delete it?\n\nDo you approve it, yes or no?');
      chatService.decide.mockImplementationOnce(async () => chatService.messages.update((m) => [...m, message('assistant', 'Deleted.')]));
      says(session, 'u3', control('yes', 'confirm'));
      await flush();
      expect(aloud.texts.at(-1)).toBe('Gist: Deleted.');

      chatService.send.mockImplementationOnce(async () => chatService.messages.update((m) => [...m, message('user', 'one more')]));
      says(session, 'u4', chat('one more')); // cancelled: there is no answer
      await flush();
      voice.setReplies(false);
      chatService.send.mockImplementationOnce(async () => chatService.messages.update((m) => [...m, message('assistant', 'Silent.')]));
      says(session, 'u5', chat('and that'));
      await flush();
      expect(gists.length).toBe(3);
    });

    it('a click on Yes is answered aloud in a conversation only', async () => {
      const { voice } = setup({ status: TALKS });
      router = () => of({ ...ui('yes', 'Removed T R 7.'), speak: 'Removed T R 7.' });
      await voice.answer('yes');
      expect(aloud.texts).toEqual([]);
      await voice.start();
      await voice.answer('yes');
      expect(aloud.texts).toEqual(['Removed T R 7.']);
    });

    it('browser speech: its own words do not stop it, others do, and the server is told what was being said', async () => {
      const { voice } = setup({ status: { ...BROWSER, replies: true } });
      await voice.start();
      const rec = FakeRecognition.last!;
      router = () => of(answer('S 7 is the longest line, 840 metres.'));
      rec.hear('which line is the longest');
      await flush();
      const voiced = aloud.said[0];
      expect(bodies[0].speaking).toBeUndefined();
      rec.hear('is the longest line', false);
      expect(voiced.log).toEqual([]);
      const { answer: later, give } = held();
      router = () => later;
      rec.hear('zoom', false);
      expect(voiced.log.at(-1)).toBe('pause');
      rec.hear('zoom in');
      await flush();
      expect(bodies[1].speaking).toBe('S 7 is the longest line, 840 metres.');
      await give(ui('zoom in', 'Zooming in'));
      expect(voiced.log.at(-1)).toBe('stop');
    });
  });

  describe('status errors and failed streams (F2)', () => {
    it('Gridwright Voice configured but loading or unauthorised: the toast says why, browser speech is used', async () => {
      const { voice, store } = setup({ status: { engine: 'browser', configured: true, reachable: true, error: 'loading' } });
      await voice.start();
      expect(store.toast()).toEqual({ text: 'Gridwright Voice is loading the speech model; using browser speech for now', tone: 'info' });
      expect(voice.engine()).toBe('browser');
      expect(voice.listening()).toBe(true);
      expect(FakeSession.all).toEqual([]);
      voice.stop();
      status.error = 'unauthorised';
      await voice.start();
      expect(store.toast()).toEqual({ text: "Gridwright Voice rejected the app's API key; using browser speech", tone: 'info' });
      voice.stop();
      status.error = null;
      status.engine = 'gridwright-voice';
      await voice.start();
      expect(voice.engine()).toBe('gridwright-voice'); // back once the status says so
      expect(FakeSession.all).toHaveLength(1);
    });

    it("a stream that fails before ready shows the server's reason, else the generic text", async () => {
      const { voice, store } = setup({ status: GRID_VOICE });
      let error: Error = new EngineUnavailable('Invalid API key', true, 'unauthorised');
      makeSession = (o) => Object.assign(new FakeSession(o), { openError: error });
      await voice.start();
      expect(store.toast()).toEqual({ text: "Gridwright Voice rejected the app's API key; using browser speech", tone: 'info' });
      expect(voice.engine()).toBe('browser');
      expect(voice.listening()).toBe(true); // browser speech took over
      voice.stop();
      error = new EngineUnavailable('The Gridwright Voice stream closed (1008 busy).', true, 'engine_unavailable');
      status.engine = 'gridwright-voice'; // the status still offers it: tried again
      await voice.start();
      expect(store.toast()).toEqual({ text: 'The Gridwright Voice stream closed (1008 busy); using browser speech', tone: 'info' });
      voice.stop();
      error = new EngineUnavailable('Gridwright Voice did not answer in time');
      await voice.start();
      expect(store.toast()).toEqual({ text: 'Gridwright Voice is not available; using browser speech', tone: 'info' });
    });
  });
});
