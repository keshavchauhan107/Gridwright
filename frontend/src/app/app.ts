import { ChangeDetectionStrategy, Component, ElementRef, OnInit, computed, effect, inject, signal, untracked, viewChild } from '@angular/core';

import { ChatService } from './core/chat.service';
import { UiAction } from './core/models';
import { Tooltips } from './core/tooltips';
import { WorkspaceStore } from './core/workspace.store';
import { ChatPanelComponent } from './features/chat/chat-panel.component';
import { IconComponent } from './features/chat/ui/icon.component';
import { CameraComponent } from './features/camera/camera.component';
import { MapViewComponent } from './features/map/map-view.component';
import { SideDrawerComponent } from './features/shell/side-drawer.component';
import { SketchReviewComponent } from './features/sketch/sketch-review.component';
import { SketchUploadComponent } from './features/sketch/sketch-upload.component';
import { buildScreenContext } from './features/voice/screen-context';

/** The review of a drawing shows it twice, beside a list of what is to be checked. */
const REVIEW_PX = 890;

@Component({
  selector: 'app-root',
  host: { '(window:resize)': 'resize()', '(window:keydown.escape)': 'store.showCanvas()' },
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [MapViewComponent, SideDrawerComponent, ChatPanelComponent, SketchReviewComponent, SketchUploadComponent, IconComponent,
    CameraComponent],
  template: `
    <div class="shell" [class.full]="store.chatCollapsed()" [class.hier-off]="store.drawerCollapsed()"
      [class.compact]="store.compact()" [style.--drawer-w]="store.drawerWidth() + 'px'">
      <!-- Left drawer (Network hierarchy | Properties): collapses to an edge tab like the assistant on the right -->
      <app-side-drawer [class.hidden]="store.drawerCollapsed()" [attr.aria-hidden]="store.drawerCollapsed()" />
      <div #mapCol class="map-col" [inert]="store.panelOpen()" [class.covered]="!!store.sketchJob() || store.sketchUploadOpen()">
        <!-- chips at the top of the left edge, below the search: each opens the drawer on its tab; in the Schematic
             view with several SLD feeders, "SLDs" opens the strip of open diagrams -->
        <div class="edge-chips" [class.below-search]="store.searchOpen()">
          @if (store.drawerCollapsed()) {
            @if (!store.compact()) {
            <button type="button" class="edge-tab left" title="Show the network hierarchy" aria-label="Show the network hierarchy"
              (click)="store.openDrawer('hierarchy')">
              <svg viewBox="0 0 24 24"><path d="M12 3 3 8l9 5 9-5-9-5zM3 13l9 5 9-5M3 17.5l9 5 9-5" /></svg><span>Network</span>
            </button>
            }
            <!-- Library while something is being placed, Properties while something is selected -->
            @if (placing()) {
              <button type="button" class="edge-tab left" title="Show the library" aria-label="Show the library"
                (click)="store.openDrawer('library')">
                <svg viewBox="0 0 24 24"><path d="M8.3 10a.7.7 0 0 1-.6-1L11.4 3a.7.7 0 0 1 1.2 0L16.3 9a.7.7 0 0 1-.6 1z" /><rect x="3" y="14" width="7" height="7" rx="1" /><circle cx="17.5" cy="17.5" r="3.5" /></svg><span>Library</span>
              </button>
            }
            @if (selecting()) {
              <button type="button" class="edge-tab left" title="Show the properties" aria-label="Show the properties"
                (click)="store.openDrawer('properties')">
                <svg viewBox="0 0 24 24"><path d="M4 6h16M4 12h10M4 18h7" /></svg><span>Properties</span>
              </button>
            }
          }
          @if (store.view() === 'schematic' && store.sldSelection().size > 1) {
            <button type="button" class="edge-tab left sld" [class.on]="store.sldStripOpen()" data-testid="sld-feeder-chips"
              [title]="store.sldStripOpen() ? 'Hide the open single-line diagrams' : 'Open single-line diagrams — ' + store.sldSelection().size + ' feeders'"
              [attr.aria-expanded]="store.sldStripOpen()" (click)="store.sldStripOpen.set(!store.sldStripOpen())">
              <svg viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" /></svg>
              <span>SLDs</span><b>{{ store.sldSelection().size }}</b>
            </button>
          }
        </div>
        <app-map-view />
        <!-- importing a drawing: lazy chunks, loaded the first time it is used -->
        @if (store.sketchJob()) {
          @defer (on immediate) { <app-sketch-review /> }
          @loading (minimum 200ms) { <div class="cover-note" role="status">Loading the review...</div> }
          @error {
            <div class="cover-note" role="alert">The review could not be loaded. Reload the page.
              <button type="button" (click)="store.sketchJob.set(null)">Close</button></div>
          }
        }
        @if (store.sketchUploadOpen()) {
          @defer (on immediate) { <app-sketch-upload /> }
          @error {
            <div class="cover-note" role="alert">The import could not be loaded. Reload the page.
              <button type="button" (click)="store.sketchUploadOpen.set(false)">Close</button></div>
          }
        }
        @if (store.camera() === 'starting' || store.camera() === 'on') {
          @defer (on immediate) { <app-camera /> }
        }
        @if (store.chatCollapsed() && !store.compact()) {
          <button type="button" class="chat-tab edge-tab right" [class.busy]="chat.streaming()" [class.unread]="unread()" data-testid="chat-tab"
            [title]="chat.streaming() ? 'Show the assistant — working on your request (' + (chat.status() || 'Thinking') + ')' : unread() ? 'Show the assistant — the answer is ready' : 'Show the assistant'"
            [attr.aria-label]="chat.streaming() ? 'Show the assistant (working)' : unread() ? 'Show the assistant (new answer)' : 'Show the assistant'"
            (click)="store.toggleChat()">
            <app-icon name="chat" /><span>Assistant</span>
            @if (chat.streaming()) {
              <i class="badge busy" aria-hidden="true"></i>
            } @else if (unread()) {
              <i class="badge new" aria-hidden="true">1</i>
            }
          </button>
        }
      </div>
      <!-- kept alive while hidden so a running answer and the draft survive collapsing -->
      <app-chat-panel [class.hidden]="store.chatCollapsed()" [attr.aria-hidden]="store.chatCollapsed()" />
      @if (store.compact()) {
        @if (store.panelOpen()) {
          <div class="shade" aria-hidden="true" (click)="store.showCanvas()"></div>
        }
        <nav aria-label="Workspace">
          <button [attr.aria-pressed]="!store.panelOpen()" (click)="store.showCanvas()">
            {{ store.view() === 'schematic' ? 'Schematic' : 'Map' }}
          </button>
          <button [attr.aria-pressed]="!store.drawerCollapsed()" (click)="store.openDrawer('hierarchy')">Network</button>
          <button [attr.aria-pressed]="!store.chatCollapsed()" (click)="store.chatCollapsed() && store.toggleChat()">
            Chat @if (chat.streaming()) { … } @else if (unread()) { <span aria-label="New answer">●</span> }
          </button>
        </nav>
      }
    </div>
    @if (store.toast(); as toast) {
      <div class="toast" [class]="toast.tone" role="status">{{ toast.text }}</div>
    }
  `,
  styles: `
    .shell { display: grid; --chat-w: 470px; --left-w: min(var(--drawer-w), 100% - 450px - var(--chat-w));
      grid-template-columns: var(--left-w) minmax(0, 1fr) var(--chat-w);
      grid-template-rows: minmax(0, 1fr); height: 100vh; height: 100dvh; overflow: hidden; }
    .shell.full { --chat-w: 0px; }
    .shell.hier-off { --left-w: 0px; }
    /* the collapsed hierarchy's tab sits on the left edge: the SLD editor's left bars keep clear of it */
    .shell.hier-off .map-col { --ole-left-inset: 34px; }
    app-side-drawer.hidden { visibility: hidden; overflow: hidden; border: 0; }
    .shell > * { min-height: 0; }
    .map-col { position: relative; min-width: 0; }
    .map-col > app-map-view { position: absolute; inset: 0; }
    .map-col.covered > app-map-view { isolation: isolate; } /* else its search and view switch lie on top of what covers it */
    app-chat-panel.hidden { visibility: hidden; overflow: hidden; }
    .cover-note { position: absolute; inset: 0; z-index: 20; display: flex; align-items: center; justify-content: center; gap: 12px;
      background: #f6f7f8; color: #4a5361; font-size: 13px; }
    /* Edge tabs of the collapsed side panels: vertically centred, below the map's tool column (which ends near
       y = 320) and between the SLD editor's top bar and bottom bars, so nothing overlaps them. */
    .edge-tab { position: absolute; top: 50%; transform: translateY(-50%); z-index: 30; display: flex; flex-direction: column; align-items: center;
      gap: 8px; padding: 12px 7px; border: 1px solid #e3e6ea; background: #fff; color: var(--brand);
      cursor: pointer; font: inherit; font-size: 12px; font-weight: 600; }
    .edge-tab.right { right: 0; border-right: 0; border-radius: 10px 0 0 10px; box-shadow: -2px 2px 10px rgba(20, 30, 40, .12); }
    .edge-tab.left { left: 0; border-left: 0; border-radius: 0 10px 10px 0; box-shadow: 2px 2px 10px rgba(20, 30, 40, .12); }
    .edge-chips { position: absolute; left: 0; top: 72px; z-index: 30; display: flex; flex-direction: column; gap: 8px; transition: top .15s; }
    /* the open search box (map-view .search-box: 54px from the top, about 52px high) gets the room; its results list covers the chips */
    .edge-chips.below-search { top: 116px; }
    .edge-tab.sld { color: #0891b2; }
    .edge-tab.sld:hover, .edge-tab.sld.on { background: #ecfeff; }
    .edge-tab.sld b { writing-mode: horizontal-tb; min-width: 18px; height: 18px; padding: 0 4px; border-radius: 9px; background: #0891b2;
      color: #fff; font-size: 11px; display: grid; place-items: center; }
    .edge-chips .edge-tab { position: static; transform: none; }
    .edge-tab span { writing-mode: vertical-rl; transform: rotate(180deg); letter-spacing: .03em; }
    .edge-tab app-icon { font-size: 16px; }
    .edge-tab svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .edge-tab:hover { background: #f6fbf8; }
    /* the collapsed assistant: a spinner while it works, a badge when an answer arrived unseen */
    .chat-tab { overflow: visible; }
    .chat-tab .badge { position: absolute; top: -7px; left: -7px; width: 18px; height: 18px; border-radius: 50%; font-style: normal;
      display: grid; place-items: center; font-size: 10.5px; font-weight: 700; color: #fff; box-shadow: 0 0 0 2px #fff; }
    .chat-tab .badge.busy { background: #fff; border: 2.5px solid var(--brand); border-right-color: transparent; box-shadow: none;
      width: 16px; height: 16px; top: -6px; left: -6px; animation: tab-spin .8s linear infinite; }
    .chat-tab .badge.new { background: #e8590c; animation: tab-pop .3s ease-out; }
    .chat-tab.unread { border-color: #f4b183; }
    @keyframes tab-spin { to { transform: rotate(360deg); } }
    @keyframes tab-pop { from { transform: scale(.3); } }
    @media (prefers-reduced-motion: reduce) { .chat-tab .badge { animation: none !important; } }
    .toast { position: fixed; left: 50%; bottom: 40px; transform: translateX(-50%); background: #1f2a37; color: #fff; padding: 9px 16px;
      border-radius: 8px; font-size: 13px; z-index: 50; box-shadow: 0 6px 18px rgba(0, 0, 0, .2); max-width: 60vw; }
    .toast.error { background: #c92a2a; }
    .toast.success { background: #1a8754; }
    .shell.compact { grid-template-columns: minmax(0, 1fr); grid-template-rows: minmax(0, 1fr) auto; }
    .compact > :is(.map-col, app-side-drawer, app-chat-panel, .shade) { grid-area: 1 / 1; min-width: 0; }
    .compact .map-col { isolation: isolate; }
    .shade { background: rgb(20 30 40 / 24%); z-index: 1; }
    .compact app-side-drawer, .compact app-chat-panel { z-index: 2; width: min(100%, 420px); box-shadow: 0 0 22px #14203025; }
    .compact app-chat-panel { justify-self: end; width: min(100%, 470px); }
    @media (max-width: 600px) {
      .compact app-side-drawer, .compact app-chat-panel { width: 100%; }
    }
    nav { display: flex; grid-row: 2; padding: 4px 6px calc(4px + env(safe-area-inset-bottom)); background: #fff;
      border-top: 1px solid var(--line); gap: 4px; }
    nav button { flex: 1; height: 44px; background: transparent; border: 0; border-radius: 8px; color: var(--text);
      font: inherit; font-weight: 600; cursor: pointer; }
    nav button[aria-pressed=true] { color: var(--brand); background: #e8f5ef; }
    nav span { color: #e8590c; }
  `,
})
export class App implements OnInit {
  protected readonly store = inject(WorkspaceStore);
  protected readonly chat = inject(ChatService);
  /** An answer finished while the assistant was collapsed and has not been seen yet. */
  protected readonly unread = signal(false);
  /** Left-edge chips beyond Network: Library while placing, Properties while something is selected. */
  protected readonly placing = this.store.placingNow;
  protected readonly selecting = this.store.selectingNow;
  private readonly mapCol = viewChild.required<ElementRef<HTMLElement>>('mapCol');

  constructor() {
    let wasStreaming = false;
    effect(() => {
      const streaming = this.chat.streaming();
      const collapsed = this.store.chatCollapsed();
      if (!collapsed) this.unread.set(false);
      else if (wasStreaming && !streaming) this.unread.set(true);
      wasStreaming = streaming;
    });
    inject(Tooltips).start(); // styled tooltips for every title in the app
    // map network tools only act on the map: leaving it ends an active tool
    effect(() => {
      if (this.store.view() !== 'geo') untracked(() => this.store.activeTool() && this.store.selectTool(null));
    });
    effect(() => {
      const selected = this.store.selected();
      if (!selected || selected === this.store.selectedQuietly) return;
      if (untracked(() => this.store.view()) === 'geo') untracked(() => this.store.openDrawer('properties'));
    });
    effect(() => {
      if (this.store.sketchUploadOpen() || this.store.camera() === 'starting') {
        untracked(() => this.store.showCanvas());
      }
    });
    // where there is little room, the left panel makes way for a review; not stored, because the user did not choose it
    let folded = false;
    effect(() => {
      const reviewing = !!this.store.sketchJob();
      untracked(() => {
        if (reviewing && this.store.compact()) {
          this.store.showCanvas();
        } else if (reviewing && !this.store.drawerCollapsed() && this.mapCol().nativeElement.clientWidth < REVIEW_PX) {
          folded = true;
          this.store.drawerCollapsed.set(true);
        } else if (!reviewing && folded) {
          folded = false;
          if (!this.store.compact()) this.store.drawerCollapsed.set(false);
        }
      });
    });
  }

  protected resize(): void {
    this.store.layoutPanels(window.innerWidth);
  }

  ngOnInit(): void {
    this.resize();
    void this.store.init();
    // Test hook for UI direction (Playwright MCP, e2e): ?uiHook=1 exposes the same UI actions the agents send
    // (including the voice ones: set_view, zoom, open_panel, close_panel, clear_selection, clear_route).
    if (new URLSearchParams(location.search).has('uiHook')) {
      (window as any).gridplanUi = {
        apply: (actions: UiAction[]) => this.store.applyActions(actions),
        state: () => ({
          feeder: this.store.activeFeeder(),
          view: this.store.view(),
          overlay: this.store.studyOverlay()?.name ?? null,
          study: this.store.studyOverlay()?.study_id ?? null,
          findings: this.store.findings().length,
          /** What the agents see with every message (docs/voice-control.md §4). */
          screen: buildScreenContext(this.store),
        }),
      };
    }
  }
}
