/**
 * `<sld-onboarding-card>` — first-visit onboarding card. Port of the React
 * original's `components/OnboardingCard.tsx`. Surfaces the canonical drawing
 * flow: place a component → wire pins together (drag to empty space =
 * junction) → reach for a busbar only when several circuits share one rail.
 * On a circuit diagram the third step is the supply rails (L / N, +24V / 0V)
 * instead.
 *
 * Visibility: shown until the user dismisses it (persisted to localStorage),
 * regardless of whether the canvas is empty — the card and the sample
 * diagram together form the first-impression. The card is
 * `pointer-events: none` so users can press-and-drag right through it (e.g.,
 * the busbar drag the card just told them to perform); only the dismiss
 * controls accept clicks.
 */

import { ChangeDetectionStrategy, Component, computed, inject } from '@angular/core';
import { Cable, Equal, Minus, Shapes, X } from 'lucide';
import { useOnboarding } from '../../core/hooks/use-onboarding';
import { termKey } from '../../core/i18n/circuit-terms';
import { isCircuitDiagram } from '../../core/model';
import { SldI18n } from '../i18n/i18n.service';
import { SldIconDirective } from '../shared/icon.component';
import { fromStore, select } from '../store/store-signal';

@Component({
  selector: 'sld-onboarding-card',
  imports: [SldIconDirective],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (!dismissed()) {
      <div
        role="dialog"
        [attr.aria-label]="i18n.t('onboard.title')"
        class="ole-glass pointer-events-none absolute left-1/2 top-1/2 z-10 w-[min(420px,calc(100vw-2rem))] -translate-x-1/2 -translate-y-1/2 rounded-2xl border border-border p-5 shadow-md"
      >
        <div class="flex items-center justify-between">
          <h2 class="text-sm font-semibold">{{ i18n.t('onboard.title') }}</h2>
          <button
            type="button"
            (click)="dismiss()"
            [attr.aria-label]="i18n.t('onboard.dismiss')"
            class="pointer-events-auto rounded-md p-1 text-muted-foreground hover:bg-accent hover:text-accent-foreground"
          >
            <svg [sldIcon]="X" class="size-3.5"></svg>
          </button>
        </div>
        <ol class="mt-3 space-y-2.5">
          @for (s of steps(); track s.n) {
            <!-- Step -->
            <li class="flex items-start gap-2.5">
              <span
                class="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-[color-mix(in_oklch,var(--selection)_18%,transparent)] font-mono text-[10px] font-semibold tabular-nums text-[var(--selection)]"
                aria-hidden="true"
              >
                {{ s.n }}
              </span>
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-1.5 text-xs font-medium">
                  <span class="text-muted-foreground [&>svg]:size-3.5"><svg [sldIcon]="s.icon"></svg></span>
                  <span>{{ s.title }}</span>
                </div>
                <p class="mt-0.5 text-[11px] leading-snug text-muted-foreground">
                  {{ s.body }}
                </p>
              </div>
            </li>
          }
        </ol>
        <button
          type="button"
          (click)="dismiss()"
          class="pointer-events-auto mt-4 w-full rounded-md bg-primary py-1.5 text-xs font-medium text-primary-foreground hover:bg-primary/90"
        >
          {{ i18n.t('onboard.dismiss') }}
        </button>
      </div>
    }
  `,
})
export class SldOnboardingCard {
  protected readonly i18n = inject(SldI18n);
  protected readonly X = X;

  protected readonly dismissed = fromStore(useOnboarding, (s) => s.dismissed);
  // Circuit diagrams get the rail tip in place of the busbar one.
  private readonly circuit = select((s) => isCircuitDiagram(s.diagram));

  protected readonly steps = computed(() => {
    const circuit = this.circuit();
    const t = this.i18n;
    return [
      { n: 1, icon: Shapes, title: t.t('onboard.step1.title'), body: t.t('onboard.step1.body') },
      { n: 2, icon: Cable, title: t.t('onboard.step2.title'), body: t.t('onboard.step2.body') },
      {
        n: 3,
        icon: circuit ? Equal : Minus,
        title: t.t(termKey('onboard.step3.title', circuit)),
        body: t.t(termKey('onboard.step3.body', circuit)),
      },
    ];
  });

  protected dismiss(): void {
    useOnboarding.getState().dismiss();
  }
}
