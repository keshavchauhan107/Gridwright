import { ChangeDetectionStrategy, Component, ElementRef, OnDestroy, OnInit, inject, signal, viewChild } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { ApiService } from '../../core/api.service';
import { Drawing, Lens, WorkspaceStore } from '../../core/workspace.store';
import { IconComponent } from '../chat/ui/icon.component';
import { VoiceService } from '../voice/voice.service';
import { CELL_PX, KEEP_MS, Kept, cameraProblem, clipOf, detailOf, frame, jpeg, pause, sheet, still } from './camera-capture';

const DEVICE_KEY = 'gridplan.camera';
/** The longer side of a picture for the voice agent, as for one of the screen; a drawing is imported in full size. */
const PICTURE_PX = 1280;
const DRAWING_PX = 4096;
const QUALITY = 0.85;
const DRAWING_QUALITY = 0.92;
/** The last seconds are kept at two frames a second. */
const TICK_MS = 500;
/** A camera that has only just come on: the user still has to hold something up to it. */
const SETTLE_MS = 5000;
/** The camera goes off when no picture was taken for so long. */
export const IDLE_MS = 180_000;
const NO_PICTURE = 'The camera gave no picture. Try again';

/**
 * The camera: what the user shows to the voice agent, and paper sketches for the import (docs/voice-agent.md §9, §11).
 * This panel is there as long as the camera is on, so that is always to be seen; the camera stops with it. Pictures stay in
 * the browser until one is asked for, by voice or with a button, and the panel then shows the one that was sent.
 */
@Component({
  selector: 'app-camera',
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { role: 'region', 'aria-label': 'Camera', 'data-testid': 'camera-panel' },
  template: `
    <header>
      <i class="dot" [class.wait]="store.camera() !== 'on'"></i>
      <strong aria-live="polite">{{ store.camera() === 'on' ? 'Camera on' : 'Starting the camera…' }}</strong>
      @if (several()) {
        <button type="button" class="text" title="Use another camera" data-testid="camera-other" (click)="another()">Other camera</button>
      }
      <button type="button" title="Turn the camera off" aria-label="Turn the camera off" data-testid="camera-off" (click)="off()"><app-icon name="x" /></button>
    </header>
    <div class="view">
      <video #video autoplay playsinline [muted]="true" (loadeddata)="shows()"></video>
      @if (importing(); as photo) {
        <img [src]="photo" alt="The photo of the drawing" />
        <p class="note">Bringing the drawing in…</p>
      } @else if (countdown(); as seconds) {
        <p class="count" aria-hidden="true">{{ seconds }}</p>
        <p class="note">Hold it up to the camera</p>
      } @else if (store.camera() !== 'on') {
        <p class="note">Allow the camera if the browser asks</p>
      }
    </div>
    <div class="actions">
      <button type="button" class="primary" data-testid="camera-read" title="Photograph the sketch and import it as a new feeder, which you check first"
        [disabled]="busy()" (click)="read()">Read the drawing</button>
      <button type="button" data-testid="camera-attach" title="Add a photo to the message for the assistant" [disabled]="busy()" (click)="attach()">Add to message</button>
    </div>
    @if (last(); as l) {
      <p class="foot" data-testid="camera-sent"><img [src]="l.image" alt="The picture that was sent" />Sent to the AI model at {{ l.time }}</p>
    } @else {
      <p class="foot">Nothing is sent until you ask: “what does this plate say”, “read this sketch”.</p>
    }
  `,
  styles: `
    :host { position: absolute; right: 60px; bottom: 90px; z-index: 19; width: min(340px, calc(100% - 72px)); display: flex; flex-direction: column;
      background: #fff; border: 1px solid #e3e6ea; border-radius: 12px; box-shadow: 0 8px 28px rgba(20, 30, 40, .18); overflow: hidden; font-size: 13px; }
    header { display: flex; align-items: center; gap: 8px; padding: 7px 6px 7px 12px; }
    strong { flex: 1; font-weight: 600; }
    header button { display: grid; place-items: center; min-width: 24px; height: 24px; padding: 0; border: 0; border-radius: 6px; background: none;
      color: var(--muted); font: inherit; font-size: 15px; cursor: pointer; }
    header button.text { padding: 0 6px; font-size: 12px; }
    header button:hover { background: var(--surface-2); color: var(--text); }
    .dot { width: 9px; height: 9px; border-radius: 50%; background: var(--danger); animation: live 1.6s ease-in-out infinite; }
    .dot.wait { background: var(--muted); }
    @keyframes live { 50% { opacity: .35; } }
    @media (prefers-reduced-motion: reduce) { .dot { animation: none; } }
    .view { position: relative; aspect-ratio: 16 / 9; background: #10161d; }
    .view video, .view img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; }
    .view p { position: absolute; left: 50%; transform: translateX(-50%); margin: 0; color: #fff; }
    .note { bottom: 8px; padding: 3px 9px; border-radius: 6px; background: rgba(16, 22, 29, .72); font-size: 12px; white-space: nowrap; }
    .count { top: 50%; margin-top: -34px !important; font-size: 56px; line-height: 1.2; font-weight: 600; text-shadow: 0 1px 8px rgba(0, 0, 0, .6); }
    .actions { display: flex; gap: 8px; padding: 9px 12px 0; }
    .actions button { flex: 1; padding: 6px 8px; border: 1px solid #dfe3e7; border-radius: 8px; background: #fff; color: var(--text); font: inherit; cursor: pointer; }
    .actions button:hover:not(:disabled) { background: var(--surface-2); }
    .actions .primary, .actions .primary:hover:not(:disabled) { border-color: var(--brand); background: var(--brand); color: #fff; font-weight: 600; }
    .actions button:disabled { opacity: .5; cursor: default; }
    .foot { display: flex; align-items: center; gap: 8px; margin: 0; padding: 8px 12px 10px; font-size: 12px; line-height: 1.4; color: var(--muted); }
    .foot img { width: 56px; height: 32px; object-fit: cover; border: 1px solid #e3e6ea; border-radius: 4px; }
  `,
})
export class CameraComponent implements OnInit, OnDestroy, Lens {
  protected readonly store = inject(WorkspaceStore);
  private readonly api = inject(ApiService);
  private readonly voice = inject(VoiceService);
  private readonly video = viewChild.required<ElementRef<HTMLVideoElement>>('video');

  /** Seconds left to hold something up. */
  protected readonly countdown = signal<number | null>(null);
  /** The photo that is on its way to the import. */
  protected readonly importing = signal<string | null>(null);
  /** The last picture that went to the AI model. */
  protected readonly last = signal<{ image: string; time: string } | null>(null);
  /** There is another camera to change to. */
  protected readonly several = signal(false);

  private stream: MediaStream | null = null;
  /** Bumped when another stream is wanted, or none any more: one that is still on its way is stopped then. */
  private ticket = 0;
  private onSince = 0;
  private usedAt = 0;
  private reading = false;
  private kept: Kept[] = [];
  private readonly ticking = setInterval(() => this.tick(), TICK_MS);

  ngOnInit(): void {
    void this.start();
  }

  ngOnDestroy(): void {
    clearInterval(this.ticking);
    this.ticket++;
    this.stop();
    this.kept = [];
    if (this.store.lens === this) this.store.lens = null;
  }

  // ------------------------------------------------------------------ for the voice agent
  async picture(until?: number): Promise<string | null> {
    const canvas = await this.take(until === undefined ? (video) => still(video, PICTURE_PX) : () => sheet(clipOf(this.kept, until).map((k) => k.image)));
    return canvas?.toDataURL('image/jpeg', QUALITY) ?? null;
  }

  sent(image: string): void {
    this.last.set({ image, time: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) });
  }

  async read(drawing: Drawing = {}): Promise<void> {
    if (this.reading) return; // asked for twice
    this.reading = true;
    try {
      const photo = await this.take((video) => still(video, DRAWING_PX));
      const file = photo && (await jpeg(photo, DRAWING_QUALITY));
      if (!file) return this.store.notify(NO_PICTURE, 'error');
      this.importing.set(photo.toDataURL('image/jpeg', QUALITY)); // the sheet can be put down now
      // without a name the feeder gets the one on the sheet, or the date
      const { name: feeder_name, substation, voltage_kv } = drawing;
      const job = await firstValueFrom(this.api.uploadSketch(file, 'camera.jpg', { feeder_name, substation, voltage_kv }));
      this.store.sketchAutoBuild.set(null); // what was read off a photo is always checked by the user
      this.store.sketchJob.set(job.id);
      this.off();
    } catch (err: any) {
      this.store.notify(err?.error?.detail ?? 'The drawing could not be uploaded', 'error');
    } finally {
      this.reading = false;
      this.importing.set(null);
    }
  }

  // ------------------------------------------------------------------ the panel
  protected busy(): boolean {
    return this.store.camera() !== 'on' || !!this.importing() || !!this.countdown();
  }

  protected async attach(): Promise<void> {
    const photo = await this.take((video) => still(video, PICTURE_PX));
    const file = photo && (await jpeg(photo, DRAWING_QUALITY));
    if (!file) return this.store.notify(NO_PICTURE, 'error');
    this.store.openPanel('chat');
    this.voice.composer?.addFiles([new File([file], 'camera.jpg', { type: file.type })]);
  }

  protected off(): void {
    this.store.closePanel('camera');
  }

  /** Change to the next camera; the choice is remembered. */
  protected async another(): Promise<void> {
    const ids = (await cameras()).map((d) => d.deviceId);
    const now = this.stream?.getVideoTracks()[0]?.getSettings().deviceId ?? '';
    const next = ids[(ids.indexOf(now) + 1) % ids.length];
    if (!next || !this.stream) return;
    try {
      localStorage.setItem(DEVICE_KEY, next);
    } catch { /* storage unavailable: until the camera goes off */ }
    this.store.camera.set('starting');
    await this.start(next);
  }

  /** The first picture of a stream is there. */
  protected shows(): void {
    if (!this.stream || this.store.camera() !== 'starting') return;
    this.onSince = this.usedAt = Date.now();
    this.kept = [];
    this.store.lens = this;
    this.store.camera.set('on');
    void cameras().then((all) => this.several.set(all.length > 1));
  }

  // ------------------------------------------------------------------ the stream
  private async start(device = chosen()): Promise<void> {
    const ticket = ++this.ticket;
    this.stop();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { width: { ideal: 1920 }, height: { ideal: 1080 }, ...(device ? { deviceId: { ideal: device } } : { facingMode: { ideal: 'environment' } }) },
      });
      if (ticket !== this.ticket) return stream.getTracks().forEach((t) => t.stop());
      this.stream = stream;
      stream.getVideoTracks()[0]?.addEventListener('ended', () => this.stream === stream && this.lost('The camera stopped.'));
      this.video().nativeElement.srcObject = stream;
    } catch (err: any) {
      if (ticket === this.ticket) this.lost(cameraProblem(err));
    }
  }

  private stop(): void {
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
  }

  private lost(why: string): void {
    this.store.notify(why, 'error');
    this.off();
  }

  /** Twice a second: keep a frame, and turn a camera off that nobody uses. */
  private tick(): void {
    if (this.store.camera() !== 'on') return;
    const at = Date.now();
    if (at - this.usedAt > IDLE_MS) {
      this.store.notify('The camera is off: it was not used for 3 minutes', 'info');
      return this.off();
    }
    const canvas = frame(this.video().nativeElement, CELL_PX);
    if (!canvas) return;
    const detail = detailOf(canvas);
    void jpeg(canvas, QUALITY).then((image) => image && (this.kept = [...this.kept.filter((k) => k.at > at - KEEP_MS), { at, detail, image }]));
  }

  /** A picture, once the user has had the time to hold something up to a camera that has only just come on. */
  private async take(picture: (video: HTMLVideoElement) => Promise<HTMLCanvasElement | null>): Promise<HTMLCanvasElement | null> {
    const ticket = this.ticket;
    for (let left; (left = this.onSince + SETTLE_MS - Date.now()) > 0 && ticket === this.ticket; ) {
      this.countdown.set(Math.ceil(left / 1000));
      await pause(Math.min(left, 100));
    }
    this.countdown.set(null);
    const taken = ticket === this.ticket ? await picture(this.video().nativeElement).catch(() => null) : null;
    this.usedAt = Date.now();
    return taken;
  }
}

async function cameras(): Promise<MediaDeviceInfo[]> {
  return (await navigator.mediaDevices.enumerateDevices().catch(() => [])).filter((d) => d.kind === 'videoinput');
}

function chosen(): string | null {
  try {
    return localStorage.getItem(DEVICE_KEY);
  } catch {
    return null;
  }
}
