import type { ScreenContext, VoiceDecision } from '../../core/models';
import { Capture, MicError, startCapture } from './audio-capture';

export { MicError };

/** An event of `WS /api/v1/voice/stream` (docs/voice-control.md §7.1): Gridwright Voice's events, `final` with a decision. */
export interface StreamEvent {
  type: 'ready' | 'speech_start' | 'partial' | 'speech_end' | 'agent' | 'final' | 'error' | string;
  text?: string;
  decision?: VoiceDecision;
  code?: string;
  message?: string;
  utterance_id?: string;
}

/**
 * Gridwright Voice is not configured, not reachable or failed before it was ready: use browser speech instead. `upstream`
 * is true when the server itself sent the error (an `error` event before `ready`, with its `code`): its message says
 * why ("unauthorised", "busy", the proxy's engine_unavailable message) and is worth showing.
 */
export class EngineUnavailable extends Error {
  override readonly name = 'EngineUnavailable';

  constructor(message: string, readonly upstream = false, readonly code: string | null = null) {
    super(message);
  }
}

/** Why the session ended, for VoiceController. */
export interface ClosedInfo {
  code: number;
  reason: string;
  /** The engine went away (code 1013 or an engine_unavailable error): browser speech should take over. */
  unavailable: boolean;
  /** The client asked to stop or close. */
  requested: boolean;
  /** After `stop`, the server did not close within STOP_WAIT_MS: the socket was closed here and late finals are lost. */
  timedOut: boolean;
}

export interface SessionOptions {
  url: string;
  /**
   * The `start` message's fields besides `type`. `mode`: in dictate mode the server sends nothing to the voice
   * agent; `session_id`: the browser tab, whose drawing goes on after the microphone was off (docs/voice-agent.md §12);
   * `replies`: they are read aloud, so the speech service can get its voice ready.
   */
  start: {
    language?: string; context: ScreenContext; thread_id?: string | null; session_id?: string; mode?: 'command' | 'dictate'; replies?: boolean;
  };
  onEvent: (event: StreamEvent) => void;
  /** The socket closed after it was ready. */
  onClosed: (info: ClosedInfo) => void;
  /** How long to wait for `ready` (the first stream may wait for the speech model to load). */
  readyTimeoutMs?: number;
  /** After `stop`, how long the server may take to flush the last utterances and close (tests shorten it). */
  stopWaitMs?: number;
  /** The microphone capture (tests pass a fake). */
  capture?: typeof startCapture;
}

/** Above this much unsent audio the connection is stalled: frames are dropped instead of piling up. */
const MAX_BUFFERED = 1 << 20;
/**
 * After `stop`, how long the server may take to flush the last utterances and close the socket. The server closes
 * as soon as every final is out (the main app relays until Gridwright Voice closes, capped at 30 s on its side too), so
 * this is a safety net: two queued finals with the `small` model on a loaded CPU take well over the 6 s used before.
 */
export const STOP_WAIT_MS = 30000;

/**
 * One listening session with Gridwright Voice through the main app: WebSocket `/api/v1/voice/stream` (start → ready), then
 * the microphone as 16 kHz PCM16 binary frames, `context` messages when the screen changes and `stop` to flush the
 * last utterance. After `stop` the socket stays open until the server has sent every pending `final` and closes it
 * (or STOP_WAIT_MS passes). Loaded with a dynamic import the first time the mic is used, so it stays out of the
 * initial bundle.
 */
export class GridVoiceSession {
  private ws: WebSocket | null = null;
  private capture: Capture | null = null;
  private requested = false; // the client asked to stop / close
  private unavailable = false;
  private timedOut = false;
  private stopTimer: ReturnType<typeof setTimeout> | null = null;

  constructor(private readonly opts: SessionOptions) {}

  /** `stop` was sent and the server has not closed the socket yet (its last finals may still arrive). */
  get finishing(): boolean {
    return this.stopTimer !== null;
  }

  /** Connect, wait for `ready`, then start the microphone. Rejects with EngineUnavailable or MicError. */
  async open(): Promise<void> {
    await this.connect();
    if (this.requested) return; // stopped while connecting: no microphone
    try {
      const capture = await (this.opts.capture ?? startCapture)((bytes) => this.sendAudio(bytes));
      if (this.requested) capture.stop(); // stopped while the browser asked for the microphone
      else this.capture = capture;
    } catch (err) {
      this.close();
      throw err;
    }
  }

  /** Send the latest screen context and voice mode (the server routes the next utterance with them). */
  sendContext(context: ScreenContext, mode?: 'command' | 'dictate'): void {
    this.sendJson({ type: 'context', context, ...(mode ? { mode } : {}) });
  }

  /** What the app says aloud from now on, or null: the server does not take it for the user's words. */
  sendSpeaking(text: string | null, playedMs = 0): void {
    this.sendJson({ type: 'speaking', text, ...(text === null ? {} : { played_ms: Math.round(playedMs) }) });
  }

  /**
   * Stop the microphone and ask the server to flush the last utterance; the socket stays open until the server has
   * sent the pending finals and closes it (STOP_WAIT_MS at most). With `discard` the open utterance is dropped first
   * (`reset`: the words said while the message was being sent are not wanted). Returns true while that wait is on,
   * false when the socket was not open and was closed at once.
   */
  stop(opts: { discard?: boolean } = {}): boolean {
    this.stopCapture();
    if (this.requested) return this.finishing;
    this.requested = true;
    if (this.ws?.readyState !== WebSocket.OPEN) {
      this.close();
      return false;
    }
    if (opts.discard) this.sendJson({ type: 'reset' });
    this.sendJson({ type: 'stop' });
    this.stopTimer = setTimeout(() => {
      this.timedOut = true;
      this.close();
    }, this.opts.stopWaitMs ?? STOP_WAIT_MS);
    return true;
  }

  /** Close at once (no final result; a pending flush is abandoned). */
  close(): void {
    this.requested = true;
    this.stopCapture();
    this.clearStopTimer();
    try {
      this.ws?.close(1000);
    } catch { /* already closed */ }
  }

  private connect(): Promise<void> {
    return new Promise<void>((resolve, reject) => {
      let settled = false;
      const ws = new WebSocket(this.opts.url);
      ws.binaryType = 'arraybuffer';
      this.ws = ws;
      const fail = (message: string, upstream = false, code: string | null = null) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        this.requested = true;
        try {
          ws.close();
        } catch { /* not open */ }
        reject(new EngineUnavailable(message, upstream, code));
      };
      const timer = setTimeout(() => fail('Gridwright Voice did not answer in time'), this.opts.readyTimeoutMs ?? 20000);
      ws.onopen = () => ws.send(JSON.stringify({ type: 'start', ...this.opts.start }));
      ws.onmessage = (m: MessageEvent) => {
        if (typeof m.data !== 'string') return;
        let event: StreamEvent;
        try {
          event = JSON.parse(m.data) as StreamEvent;
        } catch {
          return;
        }
        if (!settled) {
          if (event.type === 'error') return fail(event.message || event.code || 'Gridwright Voice is not available', true, event.code ?? null);
          if (event.type === 'ready') {
            settled = true;
            clearTimeout(timer);
            resolve();
          }
        }
        if (event.type === 'error' && event.code === 'engine_unavailable') this.unavailable = true;
        this.opts.onEvent(event);
      };
      ws.onerror = () => fail('Gridwright Voice could not be reached');
      ws.onclose = (c: CloseEvent) => {
        if (!settled) return fail(c.reason || `Gridwright Voice closed the connection (${c.code})`);
        this.stopCapture();
        this.clearStopTimer();
        this.opts.onClosed({
          code: c.code,
          reason: c.reason,
          unavailable: this.unavailable || c.code === 1013,
          requested: this.requested,
          timedOut: this.timedOut,
        });
      };
    });
  }

  private sendAudio(bytes: ArrayBuffer): void {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN || this.requested || ws.bufferedAmount > MAX_BUFFERED) return;
    ws.send(bytes);
  }

  private sendJson(message: unknown): void {
    const ws = this.ws;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(message));
  }

  private stopCapture(): void {
    this.capture?.stop();
    this.capture = null;
  }

  private clearStopTimer(): void {
    if (this.stopTimer) clearTimeout(this.stopTimer);
    this.stopTimer = null;
  }
}
