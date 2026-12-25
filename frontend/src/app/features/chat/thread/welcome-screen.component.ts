import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';

import { IconComponent } from '../ui/icon.component';

/** A capability on the welcome screen; `prompt` is the opening of a request the user completes. */
export interface Starter {
  title: string;
  detail: string;
  prompt: string;
}

/** OpenUI WelcomeScreen with conversation starters in the "long" variant (list rows with a hover arrow). */
@Component({
  selector: 'app-welcome-screen',
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="logo" aria-hidden="true">
      <svg viewBox="0 0 24 24"><path d="M13 2 4 14h7l-1 8 9-12h-7z" /></svg>
    </div>
    <h2>{{ title() }}</h2>
    <p>{{ description() }}</p>
    <ul>
      @for (s of starters(); track s.title) {
        <li>
          <button type="button" (click)="start.emit(s.prompt)">
            <span><strong>{{ s.title }}</strong><small>{{ s.detail }}</small></span><app-icon name="arrow" />
          </button>
        </li>
      }
    </ul>
  `,
  styles: `
    :host { display: flex; flex-direction: column; align-items: center; text-align: center; padding: 28px 6px 8px; animation: rise .3s ease-out; }
    .logo { width: 48px; height: 48px; border-radius: 14px; display: grid; place-items: center; background: var(--brand-soft); margin-bottom: 12px; }
    .logo svg { width: 26px; height: 26px; fill: var(--brand); }
    h2 { margin: 0 0 6px; font-size: 18px; }
    p { margin: 0 0 18px; color: #4a5361; font-size: 13.5px; line-height: 1.55; max-width: 380px; }
    ul { list-style: none; margin: 0; padding: 0; width: 100%; display: flex; flex-direction: column; gap: 6px; }
    button { width: 100%; display: flex; align-items: center; gap: 10px; text-align: left; border: 1px solid var(--line); background: #fff;
      border-radius: 10px; padding: 10px 12px; font: inherit; font-size: 13px; color: var(--text); cursor: pointer; }
    button:hover { background: var(--surface-2); border-color: #d5dbe1; }
    button span { flex: 1; display: flex; flex-direction: column; gap: 2px; }
    button strong { font-weight: 600; }
    button small { font-size: 12px; color: var(--muted); line-height: 1.4; }
    app-icon { color: var(--muted); opacity: 0; transform: translateX(-4px); transition: opacity .15s, transform .15s; }
    button:hover app-icon, button:focus-visible app-icon { opacity: 1; transform: none; }
    @keyframes rise { from { opacity: 0; transform: translateY(6px); } }
    @media (prefers-reduced-motion: reduce) { :host, app-icon { animation: none; transition: none; } }
  `,
})
export class WelcomeScreenComponent {
  readonly title = input.required<string>();
  readonly description = input('');
  readonly starters = input<Starter[]>([]);
  readonly start = output<string>();
}
