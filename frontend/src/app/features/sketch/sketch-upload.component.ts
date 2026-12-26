import { ChangeDetectionStrategy, Component, OnDestroy, inject, linkedSignal, signal } from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { ApiService } from '../../core/api.service';
import { WorkspaceStore } from '../../core/workspace.store';

const ACCEPT = 'image/png,image/jpeg,image/webp,application/pdf,image/svg+xml';
const MAX_MB = 15;
const AUTO_KEY = 'gridplan.sketch.autoBuild';

function readAuto(): boolean {
  try {
    return localStorage.getItem(AUTO_KEY) === '1';
  } catch {
    return false;
  }
}

/** Dialog: upload a single-line diagram — hand-drawn sketch, printed or CAD drawing, photo, scan or PDF. */
@Component({
  selector: 'app-sketch-upload',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="backdrop" (click)="close()"></div>
    <form class="dialog" (submit)="$event.preventDefault(); upload()" role="dialog" aria-labelledby="sketch-upload-title">
      <h2 id="sketch-upload-title">Import an SLD</h2>
      <p class="lead">Any single-line diagram: a hand-drawn sketch, a printed or CAD drawing, a photo, scan or PDF. It is
        read into an editable network that you review before anything is created, or that is built straight away.
        A drawing exported from this platform (PNG or SVG) is read exactly and becomes the feeder at once.</p>
      <label class="drop" [class.over]="over()" (dragover)="$event.preventDefault(); over.set(true)" (dragleave)="over.set(false)"
        (drop)="$event.preventDefault(); over.set(false); pick($event.dataTransfer?.files)">
        <input type="file" [accept]="accept" (change)="pick($any($event.target).files)" />
        @if (preview(); as url) {
          <img [src]="url" alt="Selected drawing" />
        } @else if (file(); as f) {
          <span class="file">{{ f.name }}</span>
        } @else {
          <span>Drop the drawing here or <u>choose a file</u><small>PNG, JPEG, WebP, PDF or SVG, up to {{ maxMb }} MB</small></span>
        }
      </label>
      <div class="row">
        <label>Feeder name <input [value]="name()" (input)="name.set($any($event.target).value)" placeholder="Leave empty to name it by date and time" /></label>
        <label>Voltage (kV) <input type="number" min="0.4" max="66" step="0.01" [value]="kv()" (input)="kv.set(+$any($event.target).value)" /></label>
      </div>
      <label>Substation (optional)
        <select [value]="substation()" (change)="substation.set($any($event.target).value)">
          <option value="">Assign later</option>
          @for (s of store.substations(); track s.code) { <option [value]="s.code">{{ s.name }} ({{ s.code }})</option> }
        </select>
      </label>
      <label class="auto"><input type="checkbox" [checked]="auto()" (change)="setAuto($any($event.target).checked)" />
        <span><b>Build automatically</b><small>Skip the review: missing lengths and loads are assumed, suggestions accepted
          and the feeder created. The review opens only if something cannot be settled.</small></span></label>
      @if (error(); as e) { <p class="error">{{ e }}</p> }
      <div class="actions">
        <button type="button" (click)="close()">Cancel</button>
        <button type="submit" class="primary" [disabled]="!file() || busy()">{{ busy() ? stage() : 'Read the drawing' }}</button>
      </div>
    </form>
  `,
  styles: `
    :host { position: absolute; inset: 0; z-index: 20; display: grid; place-items: center; }
    .backdrop { position: absolute; inset: 0; background: rgba(20, 28, 38, .35); }
    .dialog { position: relative; width: min(520px, calc(100% - 32px)); background: #fff; border-radius: 12px; padding: 20px 22px;
      box-shadow: 0 18px 50px rgba(20, 30, 40, .25); display: flex; flex-direction: column; gap: 12px; font-size: 13px; }
    h2 { margin: 0; font-size: 17px; }
    .lead { margin: 0; color: var(--muted); line-height: 1.45; }
    .drop { border: 1.5px dashed #c5ccd3; border-radius: 10px; min-height: 150px; display: grid; place-items: center; text-align: center;
      cursor: pointer; padding: 10px; color: #4a5361; position: relative; overflow: hidden; }
    .drop.over { border-color: var(--brand); background: var(--brand-soft); }
    .drop input { position: absolute; inset: 0; opacity: 0; cursor: pointer; }
    .drop small { display: block; color: var(--muted); margin-top: 4px; font-size: 11.5px; }
    .drop img { max-width: 100%; max-height: 220px; object-fit: contain; }
    .file { font-weight: 600; }
    .row { display: grid; grid-template-columns: 1fr 120px; gap: 10px; }
    label { display: flex; flex-direction: column; gap: 4px; color: #4a5361; }
    input, select { font: inherit; padding: 7px 9px; border: 1px solid #dfe3e7; border-radius: 7px; color: var(--text); }
    label.auto { flex-direction: row; align-items: flex-start; gap: 8px; cursor: pointer; }
    label.auto input { margin-top: 2px; }
    label.auto small { display: block; color: var(--muted); font-size: 11.5px; line-height: 1.4; }
    .error { margin: 0; color: var(--danger); }
    .actions { display: flex; justify-content: flex-end; gap: 8px; }
    .actions button { font: inherit; border: 1px solid #dfe3e7; background: #fff; border-radius: 8px; padding: 8px 14px; cursor: pointer; }
    .actions .primary { background: var(--brand); border-color: var(--brand); color: #fff; font-weight: 600; }
    .actions button:disabled { opacity: .55; cursor: default; }
  `,
})
export class SketchUploadComponent implements OnDestroy {
  protected readonly store = inject(WorkspaceStore);
  private readonly api = inject(ApiService);
  protected readonly accept = ACCEPT;
  protected readonly maxMb = MAX_MB;
  protected readonly file = signal<File | null>(null);
  protected readonly preview = signal<string | null>(null);
  protected readonly name = signal('');
  protected readonly kv = linkedSignal(() => this.store.meta()?.nominal_kv ?? 11);
  protected readonly substation = signal('');
  protected readonly error = signal<string | null>(null);
  protected readonly busy = signal(false);
  protected readonly over = signal(false);
  protected readonly auto = signal(readAuto());
  protected readonly stage = signal('Uploading...');

  protected setAuto(on: boolean): void {
    this.auto.set(on);
    try {
      localStorage.setItem(AUTO_KEY, on ? '1' : '0');
    } catch {
      // storage unavailable: the choice applies to this upload only
    }
  }

  protected pick(files: FileList | null | undefined): void {
    const f = files?.[0];
    if (!f) return;
    this.error.set(null);
    if (!ACCEPT.split(',').includes(f.type) && !/\.svg$/i.test(f.name)) return this.error.set('Use a PNG, JPEG, WebP or SVG image or a PDF.');
    if (f.size > MAX_MB * 1024 * 1024) return this.error.set(`The file is larger than ${MAX_MB} MB.`);
    this.revoke();
    this.file.set(f);
    this.preview.set(f.type.startsWith('image/') ? URL.createObjectURL(f) : null);
  }

  protected async upload(): Promise<void> {
    const f = this.file();
    if (!f) return;
    this.busy.set(true);
    this.error.set(null);
    const isSvg = f.type === 'image/svg+xml' || /\.svg$/i.test(f.name);
    // 1. a drawing this platform made is read exactly by the gridwright-vision service (no review needed)
    if (f.type !== 'application/pdf') {
      this.stage.set('Reading...');
      try {
        const done = await firstValueFrom(
          this.api.importExactSld(f, f.name, {
            substation: this.substation() || undefined,
            feeder_name: this.name().trim() || undefined, // empty: the drawing's own title, else date and time
            voltage_kv: this.kv() > 0 ? this.kv() : undefined,
          }),
        );
        this.store.sketchUploadOpen.set(false);
        await this.store.refreshTree();
        await this.store.openOnlyOnSld(done.feeder_code);
        const how = done.mode === 'embedded' ? 'from the diagram the PNG carries' : done.mode === 'vector' ? 'from the SVG' : 'from the picture';
        this.store.notify(`${done.feeder_name}: ${done.symbols} symbols read exactly ${how}`, 'success');
        this.busy.set(false);
        return;
      } catch (err: any) {
        const code = String(err?.error?.type ?? '').split('/').pop();
        // not a platform drawing (a sketch, a photo) or no gridwright-vision service: the sketch import below reads it
        if (isSvg) {
          this.error.set(code === 'not_exact'
            ? 'This SVG is not a drawing of the platform\'s symbols; export it as PNG or PDF to read it as a sketch.'
            : (err?.error?.detail ?? 'The SVG could not be read (is the gridwright-vision service running?).'));
          this.busy.set(false);
          return;
        }
        if (err?.status && ![422, 503].includes(err.status)) {
          this.error.set(err?.error?.detail ?? 'The upload failed.');
          this.busy.set(false);
          return;
        }
      }
    }
    // 2. any other drawing: the sketch import (vision model, review)
    this.stage.set('Uploading...');
    try {
      const job = await firstValueFrom(
        this.api.uploadSketch(f, f.name, {
          substation: this.substation() || undefined,
          // no name: the import's date and time; the feeder can be renamed later in the hierarchy
          feeder_name: this.name().trim() || importName(new Date()),
          voltage_kv: this.kv() > 0 ? this.kv() : undefined,
        }),
      );
      this.store.sketchUploadOpen.set(false);
      this.store.sketchAutoBuild.set(this.auto() ? job.id : null);
      this.store.sketchJob.set(job.id);
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? 'The upload failed.');
    } finally {
      this.busy.set(false);
    }
  }

  protected close(): void {
    this.store.sketchUploadOpen.set(false);
  }

  private revoke(): void {
    const url = this.preview();
    if (url) URL.revokeObjectURL(url);
  }

  ngOnDestroy(): void {
    this.revoke();
  }
}

/** Name of a feeder imported without one: "SLD 13 Nov 2026 14:05" (local time). */
export function importName(d: Date): string {
  const month = d.toLocaleString('en-GB', { month: 'short' });
  const pad = (n: number) => String(n).padStart(2, '0');
  return `SLD ${d.getDate()} ${month} ${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
