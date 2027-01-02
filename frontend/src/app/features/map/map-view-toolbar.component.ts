import { ChangeDetectionStrategy, Component, input, output } from '@angular/core';
import { Maximize2, Minus, Plus, Stethoscope, Type } from 'lucide';
import { SldToolbarButton } from 'ngx-sldeditor';

/**
 * The map's bottom-right view bar, in the look of the SLD editor's view toolbar (same glass pill, buttons and
 * order): zoom out, the zoom level, zoom in | fit the feeder, device labels, checks (validate the feeder).
 */
@Component({
  selector: 'app-map-view-toolbar',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [SldToolbarButton],
  template: `
    <div class="ole-root">
      <div class="ole-glass flex items-center gap-0.5 rounded-2xl border border-border p-1.5 shadow-sm" role="toolbar" aria-label="View">
        <sld-toolbar-button [icon]="Minus" label="Zoom out" hotkey="-" [iconOnly]="true" (press)="zoomOut.emit()" />
        <span class="min-w-12 rounded-md px-2 py-1 text-center text-xs tabular-nums text-muted-foreground" title="Map zoom level">z {{ zoom().toFixed(1) }}</span>
        <sld-toolbar-button [icon]="Plus" label="Zoom in" hotkey="+" [iconOnly]="true" (press)="zoomIn.emit()" />
        <div aria-hidden="true" class="mx-1 h-4 w-px bg-border"></div>
        <sld-toolbar-button [icon]="Maximize2" label="Fit the feeder" [iconOnly]="true" [disabled]="!feeder()" (press)="fit.emit()" />
        @if (labels() !== null) {
          <sld-toolbar-button [icon]="Type" label="Device labels" description="Show device names from zoom 18" [iconOnly]="true"
            [active]="labels()!" (press)="toggleLabels.emit()" />
        }
        <sld-toolbar-button [icon]="Stethoscope" label="Checks" description="Validate the active feeder against the rule book"
          [iconOnly]="true" [disabled]="!feeder()" (press)="validate.emit()" />
      </div>
    </div>
  `,
  styles: `
    :host { pointer-events: auto; max-width: 100%; }
    .ole-root { background: none; }
    [role=toolbar] { flex-wrap: wrap; justify-content: center; }
  `,
})
export class MapViewToolbarComponent {
  readonly zoom = input(0);
  /** Null in a view without labels (3D). */
  readonly labels = input<boolean | null>(true);
  readonly feeder = input<string | null>(null);
  readonly zoomIn = output<void>();
  readonly zoomOut = output<void>();
  readonly fit = output<void>();
  readonly toggleLabels = output<void>();
  readonly validate = output<void>();
  protected readonly Minus = Minus;
  protected readonly Plus = Plus;
  protected readonly Maximize2 = Maximize2;
  protected readonly Type = Type;
  protected readonly Stethoscope = Stethoscope;
}
