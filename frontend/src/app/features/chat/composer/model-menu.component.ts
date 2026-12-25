import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, computed, inject, signal, viewChild } from '@angular/core';

import type { ChatModelOption } from '../../../core/api.service';
import { ChatService } from '../../../core/chat.service';

/** One provider's look in the menu: initials on a coloured badge, and a one-line note. */
const PROVIDERS: Record<string, { short: string; color: string; note: string }> = {
  local: { short: 'L', color: '#475569', note: 'On your own server: private, no quota' },
  gemini: { short: 'G', color: '#2563eb', note: 'Google AI Studio' },
  openrouter: { short: 'OR', color: '#7c3aed', note: 'Many vendors through one key' },
  huggingface: { short: 'HF', color: '#d97706', note: 'Hugging Face inference' },
  builtin: { short: 'BP', color: '#1a8754', note: 'No AI model: instant, fixed requests only' },
};

const WORDS: Record<string, string> = { gpt: 'GPT', oss: 'OSS', ai: 'AI', it: 'IT', vl: 'VL', moe: 'MoE' };

/** "gemini-3.8-flash" → "Gemini 3.8 Flash"; "~anthropic/claude-sonnet-latest" → "Claude Sonnet (latest)"; vendor apart. */
export function prettyModel(model: string): { name: string; vendor: string } {
  if (model === 'auto') return { name: 'Default model', vendor: 'whatever the server has loaded' };
  if (model === 'planner') return { name: 'Built-in planner', vendor: 'rule-based, no AI model' };
  const raw = model.replace(/^~/, '');
  const slash = raw.lastIndexOf('/');
  const vendor = slash >= 0 ? raw.slice(0, slash) : '';
  let id = slash >= 0 ? raw.slice(slash + 1) : raw;
  const latest = /-latest$/i.test(id);
  id = id.replace(/-latest$/i, '').replace(/:free$/i, '');
  const name = id
    .split(/[-_]/)
    .filter(Boolean)
    .map((w) => WORDS[w.toLowerCase()] ?? (/^[a-z]/.test(w) ? w[0].toUpperCase() + w.slice(1) : w))
    .join(' ');
  return { name: latest ? `${name} (latest)` : name, vendor };
}

interface Row {
  id: string;
  name: string;
  vendor: string;
  provider: string;
}

/**
 * The composer's model chip and its menu (opens upwards): Auto first, then every configured model grouped by
 * provider with a coloured badge, readable names (vendor underneath), a search box, a tick on the current pick and
 * keyboard navigation (↑ ↓ Enter Esc).
 */
@Component({
  selector: 'app-model-menu',
  changeDetection: ChangeDetectionStrategy.OnPush,
  host: { '(document:pointerdown)': 'outside($event)' },
  template: `
    <button type="button" class="chip" [class.open]="open()" data-testid="chat-model" aria-haspopup="listbox" [attr.aria-expanded]="open()"
      [title]="tip()" (click)="toggle()">
      @if (current(); as c) {
        <span class="badge" [style.background]="badge(c.provider).color">{{ badge(c.provider).short }}</span>
        <span class="label">{{ c.name }}</span>
      } @else {
        <svg viewBox="0 0 24 24" class="spark"><path d="M13 2 4 14h7l-1 8 9-12h-7z" /></svg>
        <span class="label">Auto</span>
      }
      <svg viewBox="0 0 24 24" class="chev"><path d="m6 15 6-6 6 6" /></svg>
    </button>
    @if (open()) {
      <div class="menu" role="listbox" aria-label="Model" (keydown)="key($event)">
        @if (rows().length > 6) {
          <div class="search">
            <svg viewBox="0 0 24 24"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            <input #search type="text" placeholder="Search models" [value]="query()" (input)="query.set($any($event.target).value); cursor.set(0)" />
          </div>
        }
        <div class="list">
          @if (showAuto()) {
            <button type="button" role="option" class="opt auto" [class.on]="chat.model() === 'auto'" [class.cur]="cursor() === 0"
              [attr.aria-selected]="chat.model() === 'auto'" (click)="pick('auto')" (pointerenter)="cursor.set(0)">
              <span class="badge auto"><svg viewBox="0 0 24 24"><path d="M13 2 4 14h7l-1 8 9-12h-7z" /></svg></span>
              <span class="text"><span class="name">Auto</span><span class="sub">Best available, with automatic fallback</span></span>
              @if (chat.model() === 'auto') { <svg viewBox="0 0 24 24" class="tick"><path d="m5 12 5 5 9-10" /></svg> }
            </button>
          }
          @for (g of groups(); track g.provider) {
            <div class="group">
              <span class="badge sm" [style.background]="badge(g.provider).color">{{ badge(g.provider).short }}</span>
              <span>{{ g.label }}</span><small>{{ badge(g.provider).note }}</small>
            </div>
            @for (r of g.rows; track r.id) {
              <button type="button" role="option" class="opt" [class.on]="r.id === chat.model()" [class.cur]="cursor() === index(r)"
                [attr.aria-selected]="r.id === chat.model()" [attr.data-model]="r.id" (click)="pick(r.id)" (pointerenter)="cursor.set(index(r))">
                <span class="text"><span class="name">{{ r.name }}</span>@if (r.vendor) { <span class="sub">{{ r.vendor }}</span> }</span>
                @if (r.id === chat.model()) { <svg viewBox="0 0 24 24" class="tick"><path d="m5 12 5 5 9-10" /></svg> }
              </button>
            }
          } @empty {
            @if (!showAuto()) { <p class="none">No model matches “{{ query() }}”</p> }
          }
        </div>
        <footer>The pick is tried first; the others take over if it fails.</footer>
      </div>
    }
  `,
  styles: `
    :host { position: relative; display: inline-flex; }
    .chip { display: inline-flex; align-items: center; gap: 6px; height: 30px; max-width: 190px; padding: 0 8px 0 6px; border: 1px solid transparent;
      border-radius: 9px; background: none; color: #4a5361; font: inherit; font-size: 12.5px; font-weight: 500; cursor: pointer; }
    .chip:hover, .chip.open { background: var(--surface-2, #f1f3f5); border-color: var(--line, #e3e6ea); color: var(--text, #1f2a37); }
    .label { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .chip .spark { width: 15px; height: 15px; color: var(--brand); }
    .chip .chev { width: 13px; height: 13px; flex: none; opacity: .6; transition: transform .15s; }
    .chip.open .chev { transform: rotate(180deg); }
    svg { fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .badge { flex: none; display: grid; place-items: center; min-width: 18px; height: 18px; padding: 0 3px; border-radius: 5px; color: #fff;
      font-size: 9px; font-weight: 700; letter-spacing: .02em; }
    .badge.sm { min-width: 16px; height: 16px; font-size: 8.5px; }
    .badge.auto { background: var(--brand-soft, #e6f4ec); color: var(--brand); width: 26px; height: 26px; border-radius: 8px; }
    .badge.auto svg { width: 15px; height: 15px; }
    .menu { position: absolute; z-index: 40; right: 0; bottom: calc(100% + 8px); width: 300px; max-height: min(440px, 70vh); display: flex;
      flex-direction: column; background: #fff; border: 1px solid var(--line, #e3e6ea); border-radius: 14px;
      box-shadow: 0 12px 32px rgba(20, 30, 40, .18), 0 2px 6px rgba(20, 30, 40, .06); overflow: hidden; animation: rise .14s ease-out; }
    @keyframes rise { from { opacity: 0; transform: translateY(6px); } }
    .search { display: flex; align-items: center; gap: 8px; padding: 10px 12px; border-bottom: 1px solid #eef0f3; color: var(--muted); }
    .search svg { width: 15px; height: 15px; flex: none; }
    .search input { flex: 1; min-width: 0; border: 0; outline: 0; font: inherit; font-size: 13px; color: var(--text); background: none; }
    .list { flex: 1; min-height: 0; overflow-y: auto; padding: 6px; }
    .group { display: flex; align-items: center; gap: 7px; padding: 10px 8px 4px; font-size: 11.5px; font-weight: 600; color: #1f2a37; }
    .group small { margin-left: auto; font-weight: 400; color: var(--muted); font-size: 10.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .opt { display: flex; align-items: center; gap: 10px; width: 100%; padding: 7px 10px 7px 31px; border: 0; border-radius: 8px; background: none;
      font: inherit; text-align: left; color: var(--text, #1f2a37); cursor: pointer; }
    .opt.auto { padding-left: 8px; margin-bottom: 2px; }
    .opt.cur { background: var(--surface-2, #f1f3f5); }
    .opt.on { background: var(--brand-soft, #e6f4ec); }
    .text { flex: 1; min-width: 0; display: flex; flex-direction: column; }
    .name { font-size: 13px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .sub { font-size: 11px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .tick { width: 16px; height: 16px; flex: none; color: var(--brand); stroke-width: 2.4; }
    .none { margin: 12px; font-size: 12.5px; color: var(--muted); }
    footer { padding: 8px 12px; border-top: 1px solid #eef0f3; font-size: 11px; color: var(--muted); background: #fafbfc; }
    @media (prefers-reduced-motion: reduce) { .menu { animation: none; } }
  `,
})
export class ModelMenuComponent {
  protected readonly chat = inject(ChatService);
  private readonly host = inject(ElementRef).nativeElement as HTMLElement;
  private readonly searchBox = viewChild<ElementRef<HTMLInputElement>>('search');
  protected readonly open = signal(false);
  protected readonly query = signal('');
  protected readonly cursor = signal(0);

  protected readonly rows = computed<Row[]>(() =>
    this.chat.models().map((m: ChatModelOption) => ({ id: m.id, provider: m.provider, ...prettyModel(m.model) })),
  );
  private readonly filtered = computed(() => {
    const q = this.query().trim().toLowerCase();
    if (!q) return this.rows();
    const labels = new Map(this.chat.models().map((m) => [m.id, m.provider_label.toLowerCase()] as const));
    return this.rows().filter((r) => `${r.name} ${r.vendor} ${r.id} ${labels.get(r.id)}`.toLowerCase().includes(q));
  });
  protected readonly showAuto = computed(() => !this.query().trim() || 'auto'.includes(this.query().trim().toLowerCase()));
  protected readonly groups = computed(() => {
    const labels = new Map(this.chat.models().map((m) => [m.provider, m.provider_label] as const));
    const out: { provider: string; label: string; rows: Row[] }[] = [];
    for (const r of this.filtered()) {
      let g = out.find((x) => x.provider === r.provider);
      if (!g) out.push((g = { provider: r.provider, label: labels.get(r.provider) ?? r.provider, rows: [] }));
      g.rows.push(r);
    }
    return out;
  });
  /** Keyboard order: Auto (when shown) then the rows as listed. */
  private readonly order = computed(() => [...(this.showAuto() ? ['auto'] : []), ...this.groups().flatMap((g) => g.rows.map((r) => r.id))]);
  protected readonly current = computed(() => {
    const id = this.chat.model();
    return id === 'auto' ? null : (this.rows().find((r) => r.id === id) ?? null);
  });
  protected readonly tip = computed(() => {
    const c = this.current();
    if (c?.provider === 'builtin') return 'Built-in planner — instant rule-based answers, no AI model is asked';
    return c
      ? `Model: ${c.name}${c.vendor ? ` (${c.vendor})` : ''} — tried first; the others take over if it fails`
      : 'Model: Auto — the best available model, moving on when one is busy or out of quota';
  });

  constructor() {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && this.open()) this.open.set(false);
    };
    document.addEventListener('keydown', onKey);
    inject(DestroyRef).onDestroy(() => document.removeEventListener('keydown', onKey));
  }

  protected badge(provider: string): { short: string; color: string; note: string } {
    return PROVIDERS[provider] ?? { short: provider.slice(0, 2).toUpperCase(), color: '#64748b', note: '' };
  }

  protected index(r: Row): number {
    return this.order().indexOf(r.id);
  }

  protected toggle(): void {
    if (this.open()) {
      this.open.set(false);
      return;
    }
    this.chat.loadModels();
    this.query.set('');
    this.cursor.set(Math.max(0, this.order().indexOf(this.chat.model())));
    this.open.set(true);
    setTimeout(() => {
      this.searchBox()?.nativeElement.focus();
      this.host.querySelector('.opt.on')?.scrollIntoView({ block: 'nearest' });
    });
  }

  protected pick(id: string): void {
    this.chat.setModel(id);
    this.open.set(false);
  }

  protected key(e: KeyboardEvent): void {
    const n = this.order().length;
    if (!n) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      this.cursor.set((this.cursor() + (e.key === 'ArrowDown' ? 1 : n - 1)) % n);
      setTimeout(() => this.host.querySelector('.opt.cur')?.scrollIntoView({ block: 'nearest' }));
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const id = this.order()[this.cursor()];
      if (id) this.pick(id);
    }
  }

  protected outside(e: Event): void {
    if (this.open() && !this.host.contains(e.target as Node)) this.open.set(false);
  }
}
