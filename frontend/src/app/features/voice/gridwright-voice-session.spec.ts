import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Capture } from './audio-capture';
import { ClosedInfo, EngineUnavailable, GridVoiceSession, STOP_WAIT_MS, StreamEvent } from './gridwright-voice-session';

/** The browser's WebSocket, driven by the test (open, receive, serverClose). */
class FakeWebSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static last: FakeWebSocket | null = null;
  readyState = FakeWebSocket.CONNECTING;
  binaryType = 'blob';
  bufferedAmount = 0;
  readonly sent: (string | ArrayBuffer)[] = [];
  readonly closed: number[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((m: { data: unknown }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((c: { code: number; reason: string }) => void) | null = null;

  constructor(readonly url: string) {
    FakeWebSocket.last = this;
  }
  send(data: string | ArrayBuffer): void {
    this.sent.push(data);
  }
  close(code = 1000): void {
    if (this.readyState >= FakeWebSocket.CLOSING) return;
    this.readyState = FakeWebSocket.CLOSING;
    this.closed.push(code);
  }
  // the server side
  open(): void {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.();
  }
  receive(event: object): void {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
  serverClose(code = 1000, reason = ''): void {
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({ code, reason });
  }
  get json(): unknown[] {
    return this.sent.filter((s): s is string => typeof s === 'string').map((s) => JSON.parse(s));
  }
}

describe('GridVoiceSession (docs/voice-control.md §7.1)', () => {
  it('tells the server what the app says aloud, and when it is silent again', async () => {
    const { s, ws } = await listening();
    s.sendSpeaking('Added T R 2.', 412.6);
    s.sendSpeaking(null);
    expect(ws.json.slice(-2)).toEqual([{ type: 'speaking', text: 'Added T R 2.', played_ms: 413 }, { type: 'speaking', text: null }]);
  });

  let events: StreamEvent[];
  let closed: ClosedInfo[];
  let captures: number;
  let captureStops: number;
  const capture = async (): Promise<Capture> => {
    captures++;
    return { sampleRate: 16000, stop: () => captureStops++ };
  };
  const session = (extra: Partial<ConstructorParameters<typeof GridVoiceSession>[0]> = {}) =>
    new GridVoiceSession({
      url: 'ws://test/api/v1/voice/stream',
      start: { context: { view: 'geo' }, thread_id: 't1' },
      onEvent: (e) => events.push(e),
      onClosed: (info) => closed.push(info),
      capture,
      ...extra,
    });
  /** A session that is ready and listening. */
  async function listening(extra: Partial<ConstructorParameters<typeof GridVoiceSession>[0]> = {}) {
    const s = session(extra);
    const opened = s.open();
    const ws = FakeWebSocket.last!;
    ws.open();
    ws.receive({ type: 'ready' });
    await opened;
    return { s, ws };
  }

  beforeEach(() => {
    vi.stubGlobal('WebSocket', FakeWebSocket);
    events = [];
    closed = [];
    captures = 0;
    captureStops = 0;
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('opens: start first, the microphone once the server is ready', async () => {
    const { ws } = await listening();
    expect(ws.json).toEqual([{ type: 'start', context: { view: 'geo' }, thread_id: 't1' }]);
    expect(captures).toBe(1);
    expect(events).toEqual([{ type: 'ready' }]);
  });

  it('stop: the microphone stops, the socket stays open until the server closes, and a late final is delivered', async () => {
    const { s, ws } = await listening();
    expect(s.stop()).toBe(true);
    expect(s.finishing).toBe(true);
    expect(captureStops).toBe(1);
    expect(ws.json.at(-1)).toEqual({ type: 'stop' });
    expect(ws.closed).toEqual([]); // not closed from here
    const decision = { kind: 'ui', text: 'zoom in', actions: [{ type: 'zoom', zoom: 'in' }] };
    ws.receive({ type: 'final', utterance_id: 'u1', text: 'zoom in', decision });
    expect(events.at(-1)).toMatchObject({ type: 'final', text: 'zoom in', decision });
    ws.serverClose(1000);
    expect(closed).toEqual([{ code: 1000, reason: '', unavailable: false, requested: true, timedOut: false }]);
    expect(s.finishing).toBe(false);
  });

  it('stop: gives up after STOP_WAIT_MS (30 s) and says so', async () => {
    vi.useFakeTimers();
    const { s, ws } = await listening();
    s.stop();
    vi.advanceTimersByTime(STOP_WAIT_MS - 1);
    expect(ws.closed).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(ws.closed).toEqual([1000]);
    ws.serverClose(1000);
    expect(closed[0]).toMatchObject({ requested: true, timedOut: true });
    expect(STOP_WAIT_MS).toBe(30000);
  });

  it('a second stop keeps waiting; close() during the wait closes at once', async () => {
    vi.useFakeTimers();
    const { s, ws } = await listening();
    expect(s.stop()).toBe(true);
    expect(s.stop()).toBe(true); // still finishing, stop is sent once
    expect(ws.json.filter((m) => (m as { type: string }).type === 'stop')).toHaveLength(1);
    s.close();
    expect(ws.closed).toEqual([1000]);
    expect(s.finishing).toBe(false);
    ws.serverClose(1000);
    expect(closed[0]).toMatchObject({ requested: true, timedOut: false });
    vi.advanceTimersByTime(STOP_WAIT_MS); // the stop timer was cleared
    expect(ws.closed).toEqual([1000]);
  });

  it('stop with discard resets the open utterance before stopping', async () => {
    const { s, ws } = await listening();
    s.stop({ discard: true });
    expect(ws.json.slice(1)).toEqual([{ type: 'reset' }, { type: 'stop' }]);
  });

  it('stop before the socket is open closes at once (nothing to flush)', async () => {
    const s = session();
    const opened = s.open();
    const ws = FakeWebSocket.last!;
    expect(s.stop()).toBe(false);
    expect(ws.closed).toEqual([1000]);
    ws.serverClose(1000);
    await expect(opened).rejects.toBeInstanceOf(EngineUnavailable);
    expect(captures).toBe(0);
    expect(closed).toEqual([]); // never ready: no onClosed
  });

  it("an error before ready rejects with the server's reason; a timeout with this side's", async () => {
    const s = session();
    const opened = s.open();
    const ws = FakeWebSocket.last!;
    ws.open();
    ws.receive({ type: 'error', code: 'unauthorised', message: 'Invalid API key' });
    await expect(opened).rejects.toMatchObject({ name: 'EngineUnavailable', upstream: true, code: 'unauthorised', message: 'Invalid API key' });
    expect(ws.closed).toHaveLength(1);
    expect(events).toEqual([]); // not delivered as an event

    vi.useFakeTimers();
    const slow = session({ readyTimeoutMs: 500 });
    const late = slow.open();
    FakeWebSocket.last!.open();
    vi.advanceTimersByTime(500);
    await expect(late).rejects.toMatchObject({ upstream: false, code: null, message: 'Gridwright Voice did not answer in time' });
  });

  it('engine_unavailable after ready: the close is reported as unavailable', async () => {
    const { ws } = await listening();
    ws.receive({ type: 'error', code: 'engine_unavailable', message: 'Gridwright Voice broke off' });
    ws.serverClose(1013);
    expect(events.at(-1)).toMatchObject({ type: 'error', code: 'engine_unavailable' });
    expect(closed[0]).toMatchObject({ code: 1013, unavailable: true, requested: false, timedOut: false });
    expect(captureStops).toBe(1);
  });
});
