import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject } from '@angular/core';

import { DrawerTab, WorkspaceStore } from '../../core/workspace.store';
import { DevicePropertiesComponent } from '../map/device-properties.component';
import { LayersPanelComponent } from '../map/layers-panel.component';
import { MapLibraryComponent } from '../map/map-library.component';
import { EditorPanelComponent } from './editor-panel.component';

/** Narrowest and widest the drawer can be stretched to (px; the maximum is also capped at 60 % of the window). */
export const DRAWER_MIN = 280;
export const DRAWER_MAX = 900;

/**
 * The left drawer: the Network hierarchy, the SLD editor's symbol Library (Schematic view) and Properties, switched
 * by tabs. Docked beside the map / SLD like the chat on the right; « collapses it to edge chips, and its right edge
 * can be dragged to make it wider (down to DRAWER_MIN).
 *
 * In the Schematic view the Library and Properties tabs show the editor's own panels (`SldLibraryPopover`,
 * `SldRightPanel`, docked), rendered with the editor's injector so they work on its store; on the map Properties
 * is the device sheet.
 */
@Component({
  selector: 'app-side-drawer',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [LayersPanelComponent, DevicePropertiesComponent, EditorPanelComponent, MapLibraryComponent],
  template: `
    <div class="head">
      <div class="tabs" role="tablist" aria-label="Side panel">
        @for (t of tabs(); track t.id) {
          <button type="button" role="tab" [attr.aria-selected]="tab() === t.id" [class.on]="tab() === t.id"
            [attr.data-tab]="t.id" (click)="store.drawerTab.set(t.id)">
            {{ t.label }} @if (t.id === 'properties' && hasSubject()) { <i class="dot"></i> }
          </button>
        }
      </div>
      <button type="button" class="hide" title="Hide the side panel" aria-label="Hide the side panel" (click)="store.toggleDrawer()">&laquo;</button>
    </div>
    <div class="drawer-body">
      @switch (tab()) {
        @case ('hierarchy') {
          <app-layers-panel [embedded]="true" />
        }
        @case ('library') {
          @if (editorOn()) {
            @defer (on immediate) { <app-editor-panel kind="library" /> }
          } @else {
            <!-- the SLD editor's library panel over a private store: deferred, so the editor library stays lazy -->
            @defer (on immediate) { <app-map-library /> }
          }
        }
        @case ('properties') {
          @if (editorProperties()) {
            @defer (on immediate) { <app-editor-panel kind="properties" /> }
            @if (!store.sldHasSelection()) {
              <p class="empty">Select a symbol, wire or note in the single-line diagram to see its properties here.</p>
            }
          } @else if (store.selected()) {
            <app-device-properties />
          } @else {
            <p class="empty">Select a device on the map or in the single-line diagram to see its equipment, nameplate and
              settings here.</p>
          }
        }
      }
    </div>
    @if (!store.compact()) {
      <div class="grip" role="separator" aria-orientation="vertical" aria-label="Resize the side panel" title="Drag to resize"
        (pointerdown)="startResize($event)" (dblclick)="store.setDrawerWidth(340)"></div>
    }
  `,
  styles: `
    :host { position: relative; display: flex; flex-direction: column; min-width: 0; background: #fff; border-right: 1px solid #e3e6ea; }
    .head { display: flex; align-items: center; gap: 8px; padding: 8px 8px 8px 10px; border-bottom: 1px solid #eef0f2; }
    .tabs { flex: 1; display: flex; gap: 2px; padding: 2px; background: #f1f3f5; border-radius: 8px; }
    .tabs button { flex: 1; border: 0; background: none; border-radius: 6px; padding: 6px 8px; font: inherit; font-size: 13px; font-weight: 600;
      color: #5b6472; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; gap: 6px; }
    .tabs button.on { background: #fff; color: var(--text, #1f2a37); box-shadow: 0 1px 2px rgba(0, 0, 0, .08); }
    .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--brand); }
    .hide { border: 0; background: none; width: 28px; height: 28px; border-radius: 6px; cursor: pointer; color: #5b6472; font-size: 16px; }
    .hide:hover { background: #f1f3f5; }
    .drawer-body { position: relative; flex: 1; min-height: 0; overflow: auto; display: flex; flex-direction: column; }
    .empty { margin: 24px 18px; color: #5b6472; font-size: 13px; line-height: 1.5; }
    .grip { position: absolute; top: 0; right: -4px; width: 8px; height: 100%; cursor: col-resize; z-index: 40; touch-action: none; }
    .grip:hover, .grip:active { background: linear-gradient(90deg, transparent 3px, var(--brand) 3px, var(--brand) 5px, transparent 5px); }
  `,
})
export class SideDrawerComponent {
  protected readonly store = inject(WorkspaceStore);
  private stop: (() => void) | null = null;

  /** The editor's panels are available while the Schematic view shows an editor. */
  protected readonly editorOn = computed(() => this.store.view() === 'schematic' && !!this.store.sldEditorInjector());
  protected readonly editorProperties = computed(() => this.editorOn() && !this.store.fullDeviceSheet());
  /** Network always; Library while something is being placed; Properties while something is selected (as the chips). */
  protected readonly tabs = computed<{ id: DrawerTab; label: string }[]>(() => [
    { id: 'hierarchy', label: 'Network' },
    ...(this.store.placingNow() ? [{ id: 'library' as DrawerTab, label: 'Library' }] : []),
    ...(this.store.selectingNow() ? [{ id: 'properties' as DrawerTab, label: 'Properties' }] : []),
  ]);
  /** The chosen tab while it is offered, else Network. */
  protected readonly tab = computed<DrawerTab>(() => {
    const t = this.store.drawerTab();
    return this.tabs().some((x) => x.id === t) ? t : 'hierarchy';
  });
  protected readonly hasSubject = computed(() => (this.editorProperties() ? this.store.sldHasSelection() : !!this.store.selected()));

  constructor() {
    inject(DestroyRef).onDestroy(() => this.stop?.());
  }

  protected startResize(e: PointerEvent): void {
    e.preventDefault();
    const startX = e.clientX;
    const startW = (e.currentTarget as HTMLElement).parentElement!.clientWidth;
    const move = (ev: PointerEvent) => this.store.setDrawerWidth(startW + ev.clientX - startX);
    const up = () => this.stop?.();
    document.addEventListener('pointermove', move);
    document.addEventListener('pointerup', up);
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    this.stop = () => {
      document.removeEventListener('pointermove', move);
      document.removeEventListener('pointerup', up);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
      this.stop = null;
      this.store.saveDrawerWidth();
    };
  }
}
