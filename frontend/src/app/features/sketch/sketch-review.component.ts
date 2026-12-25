import { DecimalPipe } from '@angular/common';
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  ElementRef,
  computed,
  effect,
  inject,
  signal,
  viewChild,
} from '@angular/core';
import { firstValueFrom } from 'rxjs';

import { API, ApiService } from '../../core/api.service';
import {
  Finding,
  SketchAttribute,
  SketchConnection,
  SketchEquipment,
  SketchIssue,
  SketchLive,
  SketchSymbol,
  SketchView,
} from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';
import { DotMatrixLoaderComponent } from '../chat/ui/dot-matrix-loader.component';
import { SldViewerComponent, type SldViewerApi } from 'ngx-sldeditor';
import { PanZoom } from './pan-zoom';
import { idsOfRefs, refOfId, underlayOf } from '../sld/sld-document';

const WORKING = new Set(['uploaded', 'preprocessing', 'recognising']);
const ATTR_LABELS: Partial<Record<string, string>> = {
  equipment_id: 'Library equipment', kva: 'kVA', kv: 'kV', kv_secondary: 'Secondary kV', size_sqmm: 'Size (sq mm)',
  rated_a: 'Rating (A)', length_m: 'Length (m)', kvar: 'kvar', phases: 'Phases', material: 'Material', normal_open: 'Normally open',
};
const STATUS_TEXT: Record<string, string> = {
  uploaded: 'Waiting', preprocessing: 'Cleaning up the image', recognising: 'Reading the drawing', needs_review: 'Needs review',
  approved: 'Approved', rejected: 'Rejected', failed: 'Could not be read',
};
const SEVERITY_ORDER: Record<string, number> = { error: 0, warning: 1, info: 2 };


/** Review of an imported SLD: the drawing with what was recognised, the proposed system SLD, and an inspector. */
@Component({
  selector: 'app-sketch-review',
  changeDetection: ChangeDetectionStrategy.OnPush,
  // SldViewerComponent is used only inside @defer: the editor library stays a lazy chunk.
  imports: [DecimalPipe, DotMatrixLoaderComponent, SldViewerComponent],
  templateUrl: './sketch-review.component.html',
  styleUrls: ['./sketch-review.component.css', './sketch-inspector.css'],
  host: { '(document:keydown.escape)': 'onEscape()' },
})
export class SketchReviewComponent {
  protected readonly store = inject(WorkspaceStore);
  private readonly api = inject(ApiService);
  private readonly destroyRef = inject(DestroyRef);
  private readonly drawingSvg = viewChild<ElementRef<SVGSVGElement>>('drawing');
  /** The proposed SLD's viewer, once it rendered. */
  protected readonly sldViewer = signal<SldViewerApi | null>(null);

  protected readonly view = signal<SketchView | null>(null);
  protected readonly catalogue = signal<SketchSymbol[]>([]);
  protected readonly selected = signal<string | null>(null);
  protected readonly connecting = signal<string | null>(null); // terminal waiting for a node / terminal click
  protected readonly busy = signal(false);
  protected readonly acceptWarnings = signal(false);
  protected readonly imageKind = signal<'processed' | 'original'>('processed');
  protected readonly pane = signal<'both' | 'drawing' | 'sld'>('both');
  protected readonly error = signal<string | null>(null);
  protected readonly drawingZoom = new PanZoom();
  protected readonly attrLabels = ATTR_LABELS;
  protected readonly statusText = STATUS_TEXT;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private loadedFor: string | null = null;
  private sawWorking = false;

  protected readonly job = computed(() => this.view()?.job ?? null);
  protected readonly working = computed(() => WORKING.has(this.job()?.status ?? ''));
  /** Live progress while the drawing is read (and the stage that failed, when reading failed). */
  protected readonly live = computed(() => {
    const v = this.view();
    if (!v?.live) return null;
    return WORKING.has(v.job.status) || (v.job.status === 'failed' && !v.ir) ? v.live : null;
  });
  protected readonly loadFailed = signal(false);
  protected readonly ir = computed(() => this.view()?.ir ?? null);
  protected readonly equipment = computed(() => new Map((this.ir()?.equipment ?? []).map((e) => [e.id, e])));
  protected readonly nodes = computed(() => new Map((this.ir()?.nodes ?? []).map((n) => [n.id, n])));
  protected readonly symbolLabels = computed(() => new Map(this.catalogue().map((s) => [s.key, s.label])));

  /** Terminal id -> its best active connection (confirmed before proposed). */
  protected readonly terminalConn = computed(() => {
    const out = new Map<string, SketchConnection>();
    const rank = (c: SketchConnection) => (c.status === 'confirmed' ? 0 : 1);
    for (const c of this.ir()?.connections ?? []) {
      if (c.status !== 'confirmed' && c.status !== 'proposed') continue;
      const best = out.get(c.terminal_id);
      if (!best || rank(c) < rank(best) || (rank(c) === rank(best) && c.confidence > best.confidence)) out.set(c.terminal_id, c);
    }
    return out;
  });

  /** Findings sorted errors first, each with the IR element it points at. */
  protected readonly findings = computed(() =>
    [...(this.view()?.findings ?? [])]
      .filter((f) => f.severity !== 'info')
      .sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity])
      .map((f) => ({ ...f, target: this.targetOf(f) })),
  );

  /** IR equipment id -> worst finding severity (colours the boxes). */
  protected readonly severityOf = computed(() => {
    const out = new Map<string, string>();
    for (const f of this.findings()) {
      if (!f.target) continue;
      const current = out.get(f.target);
      if (!current || SEVERITY_ORDER[f.severity] < SEVERITY_ORDER[current]) out.set(f.target, f.severity);
    }
    return out;
  });

  // Values "accept_suggestions" would promote: suggested and known (backend SketchAttribute.known).
  protected readonly suggestionCount = computed(() =>
    (this.ir()?.equipment ?? []).reduce(
      (n, e) => n + Object.values(e.attributes).filter((a) => a.status === 'suggested' && a.value != null).length,
      0,
    ),
  );
  /** What auto-complete joined or left out (it writes these into the IR notes). */
  protected readonly autoNotes = computed(() =>
    (this.ir()?.meta.notes ?? []).filter((n) => n.startsWith('Auto-complete: ')).map((n) => n.slice(15)),
  );
  protected readonly openIssues = computed(() => (this.ir()?.issues ?? []).filter((i) => !i.resolved && i.severity !== 'info'));
  protected readonly crossings = computed(() => (this.ir()?.issues ?? []).filter((i) => i.kind.includes('crossing') || i.kind === 'dangling_wire'));

  protected readonly connectionLines = computed(() => {
    const ir = this.ir();
    if (!ir) return [];
    const terminals = new Map(ir.equipment.flatMap((e) => e.terminals.map((t) => [t.id, t] as const)));
    return ir.connections
      .filter((c) => c.status !== 'rejected')
      .map((c) => {
        const t = terminals.get(c.terminal_id);
        const n = this.nodes().get(c.node_id);
        return t?.point && n?.point ? { c, x1: t.point[0], y1: t.point[1], x2: n.point[0], y2: n.point[1] } : null;
      })
      .filter((l): l is NonNullable<typeof l> => !!l);
  });

  protected readonly imageUrl = computed(() => {
    const v = this.view();
    if (!v) return null;
    return v.images[this.imageKind()] ?? v.images['original'] ?? null;
  });

  // ------------------------------------------------------------------ proposed system SLD (refs -> drawn items)
  private readonly refToEquipment = computed(() => {
    const out = new Map<string, string>();
    for (const [eq, refs] of Object.entries(this.view()?.element_map ?? {})) for (const r of refs) out.set(r, eq);
    for (const [cn, node] of Object.entries(this.view()?.node_map ?? {})) out.set(`node:${node}`, cn);
    return out;
  });

  protected readonly selectedEquipment = computed(() => {
    const id = this.selected();
    return id ? this.equipment().get(id) ?? null : null;
  });

  protected readonly selectedNode = computed(() => {
    const id = this.selected();
    return id ? this.nodes().get(id) ?? null : null;
  });

  /** Viewer ids of the selection's refs, highlighted in the proposed SLD. */
  protected readonly sldHighlight = computed(() => {
    const d = this.view()?.sld;
    return d ? idsOfRefs(d, this.selectedRefs()) : [];
  });

  /** The drawing under the proposed SLD (`meta.gridplan.underlay`), stronger when the SLD has the whole pane. */
  protected readonly sldUnderlay = computed(() =>
    underlayOf(this.view()?.sld, (href) => (/^(data:|https?:|\/)/.test(href) ? href : this.fileUrl(href) ?? href), this.pane() === 'sld' ? 0.45 : 0.3),
  );

  /** Platform refs (preview) of the selection, to highlight it in the system SLD. */
  protected readonly selectedRefs = computed(() => {
    const id = this.selected();
    const v = this.view();
    if (!id || !v) return new Set<string>();
    const refs = v.element_map[id] ?? (v.node_map[id] ? [`node:${v.node_map[id]}`] : []);
    return new Set(refs);
  });

  protected readonly canApprove = computed(() => {
    const v = this.view();
    return !!v && v.can_approve && (!v.needs_warning_acceptance || this.acceptWarnings()) && !this.busy();
  });

  constructor() {
    effect(() => {
      const id = this.store.sketchJob();
      if (id && id !== this.loadedFor) {
        this.loadedFor = id;
        this.selected.set(null);
        this.acceptWarnings.set(false);
        this.view.set(null);
        this.loadFailed.set(false);
        this.sawWorking = false;
        void this.load(id, true);
      }
    });
    void firstValueFrom(this.api.sketchCatalogue()).then((c) => this.catalogue.set(c.symbols)).catch(() => undefined);
    this.destroyRef.onDestroy(() => this.stopPolling());
  }

  // ------------------------------------------------------------------ data
  private async load(id: string, fit = false): Promise<void> {
    this.stopPolling();
    try {
      const v = await firstValueFrom(this.api.sketch(id));
      if (this.store.sketchJob() !== id) return;
      const reading = WORKING.has(v.job.status);
      this.view.set(v);
      this.error.set(null);
      this.loadFailed.set(false);
      if (reading) this.sawWorking = true;
      else this.sawWorking = false;
      if (fit) this.fit();
      if (reading) this.timer = setTimeout(() => void this.load(id, true), 700);
      else if (this.store.sketchAutoBuild() === id) {
        this.store.sketchAutoBuild.set(null);
        if (v.job.status === 'needs_review') void this.autoComplete();
      }
    } catch (err: any) {
      if (this.store.sketchJob() !== id) return;
      this.error.set(err?.error?.detail ?? 'The sketch could not be loaded.');
      if (!this.view()) this.loadFailed.set(true);
    }
  }

  protected reload(): void {
    const id = this.store.sketchJob();
    if (!id) return;
    this.loadFailed.set(false);
    this.error.set(null);
    void this.load(id, true);
  }

  protected stageRunning(live: SketchLive, key: string): boolean {
    return live.stages.some((s) => s.key === key && s.status === 'running');
  }

  protected currentStage(live: SketchLive): string {
    const failed = live.stages.find((s) => s.status === 'error');
    if (failed) return `${failed.label} failed`;
    const running = live.stages.find((s) => s.status === 'running');
    if (running) return running.label;
    return live.stages.some((s) => s.status === 'done') ? 'Finishing' : 'Waiting to start';
  }

  protected symbolName(key: string): string {
    return this.symbolLabels().get(key) ?? key.replace(/_/g, ' ');
  }

  /** Label text size in image pixels, readable whatever the drawing's resolution. */
  protected labelSize(live: SketchLive): number {
    return Math.max(12, Math.round(Math.max(live.width ?? 0, live.height ?? 0) / 90));
  }

  private stopPolling(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  private fit(): void {
    const src = this.view()?.ir?.source;
    if (src?.width) this.drawingZoom.reset([0, 0, src.width, src.height]);
    this.sldViewer()?.fit();
  }

  protected async correct(corrections: Record<string, unknown>[], keepSelection = true): Promise<void> {
    const id = this.store.sketchJob();
    if (!id || this.busy()) return;
    this.busy.set(true);
    try {
      const v = await firstValueFrom(this.api.correctSketch(id, corrections));
      this.view.set(v);
      this.error.set(null);
      if (!keepSelection) this.selected.set(null);
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? 'The correction was rejected.');
    } finally {
      this.busy.set(false);
      this.connecting.set(null);
    }
  }

  // ------------------------------------------------------------------ selection and connecting
  protected select(id: string | null): void {
    if (this.drawingZoom.dragged) return;
    const pending = this.connecting();
    if (pending && id) {
      if (this.nodes().has(id)) return void this.correct([{ op: 'connect', terminal_id: pending, node_id: id }]);
      if (id.includes('.T')) return void this.correct([{ op: 'connect', terminal_id: pending, other_terminal_id: id }]);
    }
    this.selected.set(id);
  }

  protected selectRefs(refs: string[]): void {
    const map = this.refToEquipment();
    const hit = refs.map((r) => map.get(r)).find((x) => !!x);
    if (hit) this.select(hit);
  }

  /**
   * A click on the proposed SLD (a symbol, bus, junction or wire of the viewer) selects the drawn equipment or
   * connectivity node it came from, through the item's `ref` (element_map / node_map are keyed by refs).
   */
  protected pickSld(id: string): void {
    const d = this.view()?.sld;
    const ref = d ? refOfId(d, id) : null;
    if (ref) this.selectRefs([ref]);
  }

  protected selectFinding(f: { target: string | null }): void {
    if (f.target) this.selected.set(f.target);
  }

  private targetOf(f: Finding): string | null {
    const map = this.refToEquipment();
    for (const ref of f.element_ids) {
      if (ref.startsWith('sketch:')) {
        const id = ref.slice(7);
        if (this.equipment().has(id) || this.nodes().has(id)) return id;
        const issue = this.ir()?.issues.find((i) => i.id === id);
        const conn = this.ir()?.connections.find((c) => c.id === id);
        if (conn) return conn.terminal_id.split('.T')[0];
        if (issue?.element_ids[0]) return issue.element_ids[0];
      } else if (map.has(ref)) {
        return map.get(ref)!;
      }
    }
    return null;
  }

  protected startConnect(terminalId: string): void {
    this.connecting.set(this.connecting() === terminalId ? null : terminalId);
  }

  protected onEscape(): void {
    if (this.connecting()) this.connecting.set(null);
    else if (this.selected()) this.selected.set(null);
  }

  // ------------------------------------------------------------------ helpers for the template
  protected attributes(e: SketchEquipment): [string, SketchAttribute][] {
    const order = Object.keys(ATTR_LABELS);
    return Object.entries(e.attributes).sort((a, b) => order.indexOf(a[0]) - order.indexOf(b[0]));
  }

  protected inputValue(a: SketchAttribute): string {
    return a.value === null || a.value === undefined ? '' : String(a.value);
  }

  protected setAttribute(e: SketchEquipment, key: string, raw: string): void {
    const text = raw.trim();
    let value: string | number | boolean | null = text === '' ? null : text;
    if (key === 'normal_open') value = text === 'true';
    else if (text !== '' && key !== 'equipment_id' && key !== 'material' && !Number.isNaN(Number(text))) value = Number(text);
    void this.correct([{ op: 'set_attribute', equipment_id: e.id, key, value }]);
  }

  protected issuesFor(id: string): SketchIssue[] {
    return (this.ir()?.issues ?? []).filter((i) => i.element_ids.includes(id));
  }

  protected connectionsAt(nodeId: string): SketchConnection[] {
    return (this.ir()?.connections ?? []).filter((c) => c.node_id === nodeId && c.status !== 'rejected');
  }

  protected equipmentName(terminalId: string): string {
    const e = this.equipment().get(terminalId.split('.T')[0]);
    return e ? `${e.name ?? e.id} (${this.symbolLabels().get(e.symbol) ?? e.symbol})` : terminalId;
  }

  protected label(e: SketchEquipment): string {
    return e.name ?? this.symbolLabels().get(e.symbol) ?? e.symbol;
  }

  protected boxClass(e: SketchEquipment): string {
    const sev = this.severityOf().get(e.id);
    const parts = ['eq', sev ?? 'ok'];
    if (e.symbol === 'unknown') parts.push('error');
    if (this.selected() === e.id) parts.push('sel');
    return parts.join(' ');
  }

  protected nodeColour(id: string | null): string {
    if (!id) return '#9aa3ad';
    let h = 0;
    for (const ch of id) h = (h * 31 + ch.charCodeAt(0)) % 360;
    return `hsl(${h} 65% 42%)`;
  }

  protected fileUrl(path: string | null): string | null {
    return path ? (path.startsWith('/api/') ? path : `${API}${path}`) : null;
  }

  protected cimUrl(): string {
    return `${API}/sketches/${this.store.sketchJob()}/cim.xml`;
  }

  // ------------------------------------------------------------------ pan / zoom events (the drawing pane)
  protected wheel(e: WheelEvent, _which: 'drawing' = 'drawing'): void {
    const svg = this.drawingSvg()?.nativeElement;
    if (svg) this.drawingZoom.wheel(e, svg);
  }

  protected pointerMove(e: PointerEvent, _which: 'drawing' = 'drawing'): void {
    const svg = this.drawingSvg()?.nativeElement;
    if (svg) this.drawingZoom.move(e, svg);
  }

  // ------------------------------------------------------------------ actions
  protected async approve(): Promise<void> {
    const id = this.store.sketchJob();
    if (!id || !this.canApprove()) return;
    this.busy.set(true);
    try {
      const result = await firstValueFrom(this.api.approveSketch(id, this.acceptWarnings()));
      this.store.notify(`Feeder ${result.feeder.code} created from the drawing`, 'success');
      this.close();
      await this.store.openOnlyOnSld(result.feeder.code);
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? 'Approval failed.');
    } finally {
      this.busy.set(false);
    }
  }

  /** Settle everything with stated assumptions and create the feeder; the review stays open if errors remain. */
  protected async autoComplete(): Promise<void> {
    const id = this.store.sketchJob();
    if (!id || this.busy()) return;
    this.busy.set(true);
    try {
      const result = await firstValueFrom(this.api.autoCompleteSketch(id, true));
      if (result.approved) {
        this.store.notify(`Feeder ${result.approved.feeder.code} built automatically from the drawing`, 'success');
        this.close();
        await this.store.openOnlyOnSld(result.approved.feeder.code);
        return;
      }
      this.view.set(result.view);
      const n = result.remaining.length;
      this.error.set(`Auto-complete settled what it could; ${n} item${n === 1 ? '' : 's'} still need${n === 1 ? 's' : ''} you.`);
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? 'Auto-complete failed.');
    } finally {
      this.busy.set(false);
    }
  }

  protected async reject(): Promise<void> {
    const id = this.store.sketchJob();
    if (!id || !window.confirm('Discard this drawing? Nothing has been created from it.')) return;
    try {
      await firstValueFrom(this.api.rejectSketch(id));
      this.close();
    } catch (err: any) {
      this.error.set(err?.error?.detail ?? 'Could not discard the drawing.');
    }
  }

  protected async retry(): Promise<void> {
    const id = this.store.sketchJob();
    if (!id) return;
    await firstValueFrom(this.api.reprocessSketch(id));
    await this.load(id, true);
  }

  protected close(): void {
    this.stopPolling();
    this.loadedFor = null;
    this.view.set(null);
    this.store.sketchJob.set(null);
  }
}
