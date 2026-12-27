import { signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Observable, Subject, of, throwError } from 'rxjs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiService } from '../../core/api.service';
import type { SketchJob } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';
import { VoiceService } from '../voice/voice.service';
import { CameraComponent, IDLE_MS } from './camera.component';

const JPEG = 'data:image/jpeg;base64,AAAA';
/** The time the user has to hold something up to a camera that has just come on. */
const SETTLES = 6000;

/** A stream of the fake camera; `ended` is what the browser reports when it is unplugged. */
class FakeStream {
  readonly track = Object.assign(new EventTarget(), { stop: vi.fn(), getSettings: () => ({ deviceId: this.device }) });
  constructor(readonly device = 'front') {}
  getTracks = () => [this.track];
  getVideoTracks = () => [this.track];
}

describe('CameraComponent (docs/voice-agent.md §9, §11)', () => {
  let store: WorkspaceStore;
  let fixture: ComponentFixture<CameraComponent>;
  let streams: FakeStream[];
  let asked: MediaStreamConstraints[];
  let start: (c: MediaStreamConstraints) => Promise<FakeStream>;
  let devices: { kind: string; deviceId: string }[];
  let uploads: { name: string; fields: Record<string, unknown> }[];
  let uploaded: Observable<Partial<SketchJob>>;
  const composer = { draft: () => '', setDraft: () => undefined, addFiles: vi.fn() };

  const text = () => (fixture.detectChanges(), (fixture.nativeElement as HTMLElement).textContent ?? '');
  const press = (id: string) => (fixture.nativeElement as HTMLElement).querySelector<HTMLButtonElement>(`[data-testid=${id}]`)!.click();
  const later = (ms: number) => vi.advanceTimersByTimeAsync(ms);
  /** The browser has the first picture of the stream. */
  async function shows(): Promise<void> {
    await later(0);
    fixture.nativeElement.querySelector('video').dispatchEvent(new Event('loadeddata'));
    await later(0);
    fixture.detectChanges();
  }
  /** As the app does it: the panel is there while the camera is on. */
  function open(): void {
    store.openPanel('camera');
    fixture = TestBed.createComponent(CameraComponent);
    fixture.detectChanges();
  }

  beforeEach(() => {
    vi.useFakeTimers();
    globalThis.localStorage?.clear();
    streams = [];
    asked = [];
    uploads = [];
    devices = [{ kind: 'audioinput', deviceId: 'mic' }, { kind: 'videoinput', deviceId: 'front' }];
    uploaded = of({ id: 'job-1' });
    start = async () => new FakeStream();
    composer.addFiles.mockClear();
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: async (c: MediaStreamConstraints) => {
          asked.push(c);
          const stream = await start(c);
          streams.push(stream);
          return stream;
        },
        enumerateDevices: async () => devices,
      },
    });
    // jsdom draws and plays nothing
    vi.spyOn(HTMLVideoElement.prototype, 'videoWidth', 'get').mockReturnValue(1920);
    vi.spyOn(HTMLVideoElement.prototype, 'videoHeight', 'get').mockReturnValue(1080);
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage: () => undefined,
      getImageData: () => ({ data: new Uint8ClampedArray(4 * 9), width: 3, height: 3 }),
      fillRect: () => undefined,
      fillText: () => undefined,
    } as never);
    vi.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockReturnValue(JPEG);
    vi.spyOn(HTMLCanvasElement.prototype, 'toBlob').mockImplementation(function (this: HTMLCanvasElement, done: BlobCallback) {
      done(new Blob([`${this.width}x${this.height}`], { type: 'image/jpeg' }));
    });
    vi.stubGlobal('createImageBitmap', async () => ({ width: 640, height: 360, close: () => undefined }));
    TestBed.configureTestingModule({
      providers: [
        {
          provide: ApiService,
          useValue: {
            uploadSketch: (_: Blob, name: string, fields: Record<string, unknown>) => {
              uploads.push({ name, fields });
              return uploaded;
            },
          },
        },
        { provide: VoiceService, useValue: { composer, helpOpen: signal(false) } },
      ],
    });
    store = TestBed.inject(WorkspaceStore);
    store.camera.set('off');
  });
  afterEach(() => {
    fixture?.destroy();
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('is on from its first picture, without sound, and stops with its panel', async () => {
    open();
    expect(store.camera()).toBe('starting');
    expect(text()).toContain('Starting the camera');
    expect(store.lens).toBeNull();
    await shows();
    expect(asked).toHaveLength(1);
    expect(asked[0].audio).toBe(false);
    expect(store.camera()).toBe('on');
    expect(text()).toContain('Camera on');
    expect(text()).toContain('Nothing is sent until you ask');
    expect(store.lens).not.toBeNull();
    press('camera-off');
    expect(store.camera()).toBe('off');
    fixture.destroy(); // the app takes the panel away with it
    expect(streams[0].track.stop).toHaveBeenCalled();
    expect(store.lens).toBeNull();
  });

  it('gives a picture once the user has had time to hold something up, and shows what was sent', async () => {
    open();
    await shows();
    let picture: string | null | undefined;
    void store.lens!.picture().then((p) => (picture = p));
    await later(1500);
    expect(text()).toContain('Hold it up to the camera');
    expect(picture).toBeUndefined();
    await later(SETTLES);
    expect(picture).toBe(JPEG);
    expect(text()).not.toContain('Hold it up');
    void store.lens!.picture().then((p) => (picture = p === null ? null : 'again'));
    await later(700);
    expect(picture).toBe('again'); // the camera has been on for a while: at once
    store.lens!.sent(JPEG);
    expect(text()).toContain('Sent to the AI model at');
    expect(fixture.nativeElement.querySelector('[data-testid=camera-sent] img').src).toBe(JPEG);
  });

  it('gives a clip of the last seconds', async () => {
    open();
    await shows();
    await later(10_000);
    const sheets = vi.mocked(HTMLCanvasElement.prototype.toDataURL);
    sheets.mockImplementation(function (this: HTMLCanvasElement) {
      return `${this.width}x${this.height}`;
    });
    expect(await store.lens!.picture(Date.now())).toBe('1920x720'); // six frames, three in a row
  });

  it('gives none when it goes off meanwhile', async () => {
    open();
    await shows();
    const picture = store.lens!.picture();
    await later(1000);
    fixture.destroy();
    await later(1000);
    expect(await picture).toBeNull();
  });

  it('hands a drawing to the import with what was said of it, and goes off', async () => {
    open();
    await shows();
    store.sketchAutoBuild.set('another');
    const answer = new Subject<Partial<SketchJob>>();
    uploaded = answer;
    void store.lens!.read({ name: 'Lake Road', substation: 'RVSD' });
    void store.lens!.read({ name: 'Lake Road', substation: 'RVSD' }); // said twice
    await later(SETTLES);
    expect(text()).toContain('Bringing the drawing in'); // on the photo: the sheet can be put down
    expect(uploads).toEqual([{ name: 'camera.jpg', fields: { feeder_name: 'Lake Road', substation: 'RVSD', voltage_kv: undefined } }]);
    expect(store.camera()).toBe('on');
    answer.next({ id: 'job-1' });
    answer.complete();
    await later(0);
    expect(store.sketchJob()).toBe('job-1');
    expect(store.sketchAutoBuild()).toBeNull(); // what was read off a photo is always checked
    expect(store.camera()).toBe('off');
  });

  it('stays on when the import does not take the drawing', async () => {
    open();
    await shows();
    await later(SETTLES);
    uploaded = throwError(() => ({ error: { detail: 'Sketch import is not available' } }));
    fixture.detectChanges();
    press('camera-read');
    await later(1000);
    expect(store.toast()).toEqual({ text: 'Sketch import is not available', tone: 'error' });
    expect([store.camera(), store.sketchJob()]).toEqual(['on', null]);
  });

  it('adds a photo to the message', async () => {
    open();
    await shows();
    await later(SETTLES);
    store.toggleChat(); // folded away
    fixture.detectChanges();
    press('camera-attach');
    await later(1000);
    const [files] = composer.addFiles.mock.calls[0] as [File[]];
    expect(files.map((f) => [f.name, f.type])).toEqual([['camera.jpg', 'image/jpeg']]);
    expect(store.chatCollapsed()).toBe(false);
  });

  it('tells why it does not start, and is off', async () => {
    start = async () => Promise.reject(Object.assign(new Error('denied'), { name: 'NotAllowedError' }));
    open();
    await later(0);
    expect(store.toast()?.text).toContain('Camera access is blocked');
    expect(store.camera()).toBe('off');
  });

  it('is off when it was closed while the browser asked for permission', async () => {
    const allowed = new Subject<void>();
    start = () => new Promise((resolve) => allowed.subscribe(() => resolve(new FakeStream())));
    open();
    store.closePanel('camera');
    fixture.destroy();
    allowed.next();
    await later(0);
    expect(streams[0].track.stop).toHaveBeenCalled();
    expect(store.camera()).toBe('off');
  });

  it('goes off by itself when it is not used, and when it is unplugged', async () => {
    open();
    await shows();
    await later(IDLE_MS - 1000);
    void store.lens!.picture(); // in use
    await later(IDLE_MS - 1000);
    expect(store.camera()).toBe('on');
    await later(3000);
    expect(store.camera()).toBe('off');
    expect(store.toast()?.text).toBe('The camera is off: it was not used for 3 minutes');
    fixture.destroy();
    open();
    await shows();
    streams[1].track.dispatchEvent(new Event('ended'));
    expect([store.camera(), store.toast()?.text]).toEqual(['off', 'The camera stopped.']);
  });

  it('changes to the other camera and remembers it', async () => {
    devices.push({ kind: 'videoinput', deviceId: 'document' });
    start = async (c) => new FakeStream(((c.video as MediaTrackConstraints).deviceId as { ideal: string } | undefined)?.ideal ?? 'front');
    open();
    await shows();
    press('camera-other');
    await later(0);
    expect(store.camera()).toBe('starting');
    expect(streams[0].track.stop).toHaveBeenCalled();
    await shows();
    expect(streams.map((s) => s.device)).toEqual(['front', 'document']);
    expect(store.camera()).toBe('on');
    fixture.destroy();
    store.closePanel('camera');
    open();
    await shows();
    expect(streams[2].device).toBe(globalThis.localStorage ? 'document' : 'front');
  });
});
