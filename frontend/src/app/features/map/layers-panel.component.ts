import { NgTemplateOutlet } from '@angular/common';
import { ChangeDetectionStrategy, Component, computed, inject, input, output, signal } from '@angular/core';

import { TreeNode, View } from '../../core/models';
import { WorkspaceStore } from '../../core/workspace.store';

export type Availability = 'both' | 'map' | 'sld';
type Check = 'none' | 'some' | 'all';

interface Group {
  key: Availability;
  label: string;
  hint: string;
  roots: TreeNode[];
}

const GROUPS: { key: Availability; label: string; hint: string }[] = [
  { key: 'both', label: 'Map + SLD', hint: 'Georeferenced networks: drawn on the map and as single-line diagrams' },
  { key: 'map', label: 'Map only', hint: 'Feeders without a network yet: started on the map' },
  { key: 'sld', label: 'SLD only', hint: 'No map coordinates (drawings, CIM imports): single-line diagram only' },
];

/**
 * Network hierarchy: the one place that configures what the map and the single-line diagram draw. Feeders are
 * grouped by where they can be drawn (map + SLD, map only, SLD only) and then by region > sub-region >
 * substation. The checkboxes tick feeders for the current view; ticking a level ticks every feeder under it
 * (tri-state: dash when some are ticked). A feeder its view cannot draw cannot be ticked.
 */
@Component({
  selector: 'app-layers-panel',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (!embedded()) {
    <header>
      <h3>Network Hierarchy</h3>
      <button type="button" class="x" title="Hide the network hierarchy" aria-label="Hide the network hierarchy" (click)="closed.emit()">&laquo;</button>
    </header>
    }
    <div class="target">
      <span>Show on</span>
      <div class="seg" role="group" aria-label="View to configure">
        <button type="button" [class.on]="store.view() === 'geo'" (click)="store.setView('geo')">Map <small>{{ store.mapSelection().size }}</small></button>
        <button type="button" [class.on]="store.view() === 'schematic'" (click)="store.setView('schematic')">SLD <small>{{ store.sldSelection().size }}</small></button>
      </div>
    </div>
    <input class="filter" type="search" placeholder="Filter feeders" (input)="filter.set($any($event.target).value.toUpperCase())" />

    @let state = store.treeState();
    @if (state === 'loading') {
      <div class="notice" role="status">{{ store.treeUpdatedAt() ? 'Refreshing network…' : 'Loading network…' }}</div>
    } @else if (state === 'failed' || state === 'stale') {
      <div class="notice warning" role="status">
        <span>
          @if (store.treeUpdatedAt(); as updated) {
            Could not refresh the network. Last updated {{ updated.toLocaleString() }}.
          } @else {
            Could not load the network hierarchy.
          }
        </span>
        <button class="retry" type="button" (click)="store.refreshTree()">Retry</button>
      </div>
    } @else if (store.view() === 'geo' && (store.overviewError() || store.gridOverviewError())) {
      <div class="notice warning" role="status">
        <span>Map overview incomplete. Missing {{ store.overviewError() && store.gridOverviewError() ? 'feeder and grid lines' : store.overviewError() ? 'feeder lines' : 'grid lines' }}.</span>
        <button class="retry" type="button" [disabled]="store.overviewLoading()" (click)="store.loadOverview(true)">{{ store.overviewLoading() ? 'Retrying…' : 'Retry' }}</button>
      </div>
    }
    <ul class="tree" role="tree" [attr.aria-busy]="state === 'loading'">
      @for (g of groups(); track g.key) {
        @let on = allows(g.key, store.view());
        <li class="group" [class.off]="!on" role="treeitem" [attr.aria-expanded]="!isCollapsed(g.key)">
          <div class="row">
            <button type="button" class="chev" [class.closed]="isCollapsed(g.key)" [attr.aria-label]="isCollapsed(g.key) ? 'Expand ' + g.label : 'Collapse ' + g.label" [attr.aria-expanded]="!isCollapsed(g.key)" (click)="toggle(g.key)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg></button>
            <ng-container *ngTemplateOutlet="box; context: { codes: groupCodes(g), enabled: on, label: g.label }" />
            <svg class="ico" viewBox="0 0 24 24"><path d="M12 3 3 8l9 5 9-5-9-5zM3 13l9 5 9-5M3 17.5l9 5 9-5" /></svg>
            <span class="title" [title]="g.hint">{{ g.label }}</span>
            <span class="count">{{ countOf(groupCodes(g)) }}</span>
          </div>
          @if (!on) {
            <div class="note">{{ store.view() === 'geo' ? 'No map coordinates — open them on the SLD' : 'Nothing to draw as an SLD yet' }}</div>
          }
          @if (!isCollapsed(g.key)) {
            <ul role="group">
              @for (node of g.roots; track node.code) {
                <ng-container *ngTemplateOutlet="item; context: { $implicit: node, group: g.key, enabled: on, depth: 1 }" />
              }
            </ul>
          }
        </li>
      } @empty {
        @if (state === 'empty') { <li class="empty">No feeders yet</li> }
      }
    </ul>

    <ng-template #item let-node let-group="group" let-enabled="enabled" let-depth="depth">
      @if (visible(node)) {
        @let key = group + '/' + node.level + '/' + node.code;
        <li role="treeitem" [attr.aria-expanded]="node.level === 'feeder' ? null : !isCollapsed(key)">
          @if (node.level === 'feeder') {
            <div class="row feeder" [style.padding-left.px]="depth * 14" [class.active]="store.activeFeeder() === node.code">
              <ng-container *ngTemplateOutlet="box; context: { codes: [node.code], enabled: enabled, label: node.name }" />
              @if (renaming() === node.code) {
                <input class="rename" [value]="node.name" aria-label="Feeder name" (keydown.enter)="saveName(node.code, $any($event.target).value)"
                  (keydown.escape)="renaming.set(null)" (blur)="saveName(node.code, $any($event.target).value)" #ren />
              } @else {
              <button type="button" class="open" (click)="store.showCanvas(); store.focusFeeder(node.code)" [title]="node.code + ' — open'">
                <span class="name">{{ node.name }}</span>
                <span class="tags">
                  @if (node.has_map ?? node.mode !== 'schematic') { <i class="tag">Map</i> }
                  @if (node.has_sld ?? true) { <i class="tag">SLD</i> }
                  <i class="design" [class.draft]="node.status === 'draft'" [class.approved]="node.status === 'approved'">{{ node.status }}</i>
                </span>
              </button>
              <button type="button" class="pen" title="Rename this feeder" [attr.aria-label]="'Rename ' + node.name" (click)="startRename(node.code)">
                <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4l10-10-4-4L4 16z" /><path d="M13.5 6.5l4 4" /></svg>
              </button>
              }
            </div>
          } @else {
            <div class="row" [style.padding-left.px]="depth * 14">
              <button type="button" class="chev" [class.closed]="isCollapsed(key)" [attr.aria-label]="isCollapsed(key) ? 'Expand ' + node.name : 'Collapse ' + node.name" [attr.aria-expanded]="!isCollapsed(key)" (click)="toggle(key)"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg></button>
              <ng-container *ngTemplateOutlet="box; context: { codes: codesOf(node), enabled: enabled, label: node.name }" />
              <svg class="ico" viewBox="0 0 24 24"><path [attr.d]="icons[node.level]" /></svg>
              <span class="title"><span class="lvl">{{ labels[node.level] }}</span> {{ node.name }}</span>
              <span class="count">{{ countOf(codesOf(node)) }}</span>
            </div>
            @if (!isCollapsed(key)) {
              <ul role="group">
                @for (child of node.children; track child.code) {
                  <ng-container *ngTemplateOutlet="item; context: { $implicit: child, group: group, enabled: enabled, depth: depth + 1 }" />
                }
              </ul>
            }
          }
        </li>
      }
    </ng-template>

    <!-- tri-state checkbox: blue tick when every feeder below is ticked, blue dash when some are -->
    <ng-template #box let-codes="codes" let-enabled="enabled" let-label="label">
      @let state = checkOf(codes);
      <button type="button" class="box" role="checkbox" [class]="state" [disabled]="!enabled || !codes.length"
        [attr.aria-checked]="state === 'all' ? 'true' : state === 'some' ? 'mixed' : 'false'"
        [attr.aria-label]="'Show ' + label + ' on the ' + (store.view() === 'geo' ? 'map' : 'SLD')"
        [title]="enabled ? '' : (store.view() === 'geo' ? 'No map coordinates' : 'No network to draw')"
        (click)="tick(codes, state)">
        @if (state === 'all') { <svg viewBox="0 0 16 16"><path d="M3.5 8.5l3 3 6-7" /></svg> }
        @else if (state === 'some') { <svg viewBox="0 0 16 16"><path d="M4 8h8" /></svg> }
      </button>
    </ng-template>
  `,
  styles: `
    :host { display: block; padding: 10px 0 8px; font-size: 13px; }
    header { display: flex; align-items: center; padding: 0 12px 6px; }
    h3 { margin: 0; font-size: 14px; flex: 1; }
    .x { border: 0; background: none; font-size: 18px; cursor: pointer; color: var(--muted); }
    .target { display: flex; align-items: center; gap: 8px; padding: 0 12px 6px; font-size: 12px; color: var(--muted); }
    .seg { display: flex; border: 1px solid var(--line); border-radius: 7px; overflow: hidden; }
    .seg button { border: 0; background: #fff; padding: 4px 10px; font: inherit; font-size: 12px; cursor: pointer; color: #4a5361; }
    .seg button + button { border-left: 1px solid var(--line); }
    .seg button.on { background: #e8f0fe; color: #1d4ed8; font-weight: 600; }
    .seg small { font-size: 10.5px; opacity: .8; }
    .filter { margin: 4px 12px 8px; width: calc(100% - 24px); box-sizing: border-box; border: 1px solid var(--line); border-radius: 6px; padding: 5px 8px; font: inherit; font-size: 12px; }
    ul { list-style: none; margin: 0; padding: 0; }
    .tree { padding: 0 6px; }
    li { margin: 1px 0; }
    .group + .group { margin-top: 6px; border-top: 1px solid #eef0f2; padding-top: 4px; }
    .row { display: flex; align-items: center; gap: 5px; padding: 2px 4px; border-radius: 6px; min-height: 26px; }
    .row:hover { background: #f5f7f9; }
    .group > .row .title { font-weight: 600; }
    .off > .row .title, .off .name, .off .title { color: #9aa3ad; }
    .note { font-size: 11px; color: var(--muted); padding: 0 0 2px 50px; }
    /* disclosure chevron: points down when the level is open, right when it is collapsed */
    .chev { flex: none; display: grid; place-items: center; width: 20px; height: 20px; border: 0; border-radius: 4px; background: none;
      padding: 0; cursor: pointer; color: #6b7280; transition: transform .15s ease, background-color .15s; }
    .chev:hover { background: #eef1f4; color: #1f2a37; }
    .chev svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 2.4; stroke-linecap: round; stroke-linejoin: round; }
    .chev.closed { transform: rotate(-90deg); }
    .ico { width: 15px; height: 15px; flex: none; fill: none; stroke: #4a5361; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
    .title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
    .lvl { font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: .05em; font-weight: 500; }
    .count { margin-left: auto; font-size: 11px; color: var(--muted); white-space: nowrap; }
    .box { width: 16px; height: 16px; flex: none; border: 1.5px solid #9aa3ad; border-radius: 4px; background: #fff; padding: 0; cursor: pointer;
      display: grid; place-items: center; }
    .box.all, .box.some { background: #2563eb; border-color: #2563eb; }
    .box svg { width: 12px; height: 12px; fill: none; stroke: #fff; stroke-width: 2.4; stroke-linecap: round; stroke-linejoin: round; }
    .box:disabled { cursor: not-allowed; background: #f1f3f5; border-color: #d5dae0; }
    .box:focus-visible { outline: 2px solid #93b4f5; outline-offset: 1px; }
    .feeder .open { flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px; border: 0; background: none; cursor: pointer; padding: 2px 4px;
      border-radius: 5px; text-align: left; font: inherit; }
    .feeder.active { background: #e8f0fe; }
    .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; font-size: 12.5px; }
    .tags { display: flex; gap: 3px; align-items: center; flex: none; }
    .pen { flex: none; display: grid; place-items: center; width: 22px; height: 22px; border: 0; border-radius: 4px; background: none;
      color: #6b7280; cursor: pointer; opacity: 0; }
    .row.feeder:hover .pen, .pen:focus-visible { opacity: 1; }
    .pen:hover { background: #eef1f4; color: #1f2a37; }
    .pen svg { width: 13px; height: 13px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
    .rename { flex: 1; min-width: 0; font: inherit; font-size: 13px; padding: 3px 6px; border: 1px solid var(--brand); border-radius: 5px; outline: none; }
    .tag { font-style: normal; font-size: 9.5px; border: 1px solid #d5dae0; color: #5b6573; border-radius: 4px; padding: 0 3px; }
    .design { font-style: normal; font-size: 10px; color: var(--muted); }
    .design.draft { color: #e8590c; }
    .design.approved { color: var(--brand); }
    .empty { color: var(--muted); padding: 8px 12px; }
    .notice { display: flex; align-items: center; gap: 8px; margin: 0 12px 8px; padding: 9px; border-radius: 6px; color: var(--muted); font-size: 12px; line-height: 1.45; }
    .warning { background: #fff6e3; color: #78400a; border: 1px solid #f0d6a3; }
    .retry { margin-left: auto; background: white; color: inherit; border: 1px solid currentColor; border-radius: 5px; padding: 6px 10px; font: inherit; cursor: pointer; }
    .retry:disabled { cursor: wait; opacity: .7; }
  `,
  imports: [NgTemplateOutlet],
})
export class LayersPanelComponent {
  protected readonly store = inject(WorkspaceStore);
  readonly closed = output<void>();
  /** Inside the side drawer, which has its own tabs and collapse button: no header. */
  readonly embedded = input(false);
  /** Feeder whose name is being edited in place. */
  protected readonly renaming = signal<string | null>(null);

  protected startRename(code: string): void {
    this.renaming.set(code);
    // focus the field once it is rendered
    setTimeout(() => (document.querySelector('app-layers-panel input.rename') as HTMLInputElement | null)?.select());
  }

  protected async saveName(code: string, name: string): Promise<void> {
    if (this.renaming() !== code) return; // Enter already saved; this is the blur that follows
    this.renaming.set(null);
    const current = this.store.feeders().find((f) => f.code === code)?.name;
    if (name.trim() && name.trim() !== current) await this.store.renameFeeder(code, name);
  }
  protected readonly filter = signal('');
  protected readonly collapsed = signal<Set<string>>(new Set());
  protected readonly labels: Record<string, string> = {
    region: 'Region', sub_region: 'Sub-region', substation: 'SS', feeder: 'Feeder',
  };
  protected readonly icons: Record<string, string> = {
    region: 'M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3zM9 3v15M15 6v15',
    sub_region: 'M12 21s-6-5.5-6-11a6 6 0 0 1 12 0c0 5.5-6 11-6 11zM12 12a2 2 0 1 0 0-4 2 2 0 0 0 0 4',
    substation: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
  };

  /** The hierarchy split by where feeders can be drawn; empty groups and branches are left out. */
  protected readonly groups = computed<Group[]>(() => {
    const tree = this.store.tree();
    return GROUPS.map((g) => ({ ...g, roots: prune(tree, (f) => availability(f) === g.key) })).filter((g) => g.roots.length);
  });

  /** Feeder codes below a branch that pass the filter (memoised per tree / filter). */
  private readonly leafCache = computed(() => {
    this.filter();
    return new WeakMap<TreeNode, string[]>();
  });

  protected allows(group: Availability, view: View): boolean {
    return group === 'both' || (group === 'map') === (view === 'geo');
  }

  protected codesOf(node: TreeNode): string[] {
    const cache = this.leafCache();
    let codes = cache.get(node);
    if (!codes) {
      codes = node.level === 'feeder' ? (this.visible(node) ? [node.code] : []) : node.children.flatMap((c) => this.codesOf(c));
      cache.set(node, codes);
    }
    return codes;
  }

  protected groupCodes(g: Group): string[] {
    return g.roots.flatMap((r) => this.codesOf(r));
  }

  protected checkOf(codes: string[]): Check {
    const sel = this.store.selection();
    const n = codes.reduce((sum, c) => sum + (sel.has(c) ? 1 : 0), 0);
    return n === 0 ? 'none' : n === codes.length ? 'all' : 'some';
  }

  protected countOf(codes: string[]): string {
    const sel = this.store.selection();
    const n = codes.reduce((sum, c) => sum + (sel.has(c) ? 1 : 0), 0);
    return n ? `${n}/${codes.length}` : `${codes.length}`;
  }

  /** Tick every feeder below (none or some ticked), or untick them all (all ticked). */
  protected tick(codes: string[], state: Check): void {
    const view = this.store.view();
    const changed = this.store.setSelected(view, codes, state !== 'all');
    if (state !== 'all' && changed.length && view === 'geo') this.store.fitFeeders(changed);
  }

  protected isCollapsed(key: string): boolean {
    return this.collapsed().has(key);
  }

  protected toggle(key: string): void {
    const next = new Set(this.collapsed());
    if (next.has(key)) next.delete(key);
    else next.add(key);
    this.collapsed.set(next);
  }

  protected visible(node: TreeNode): boolean {
    const f = this.filter();
    if (!f) return true;
    if (node.level === 'feeder') return node.name.toUpperCase().includes(f) || node.code.toUpperCase().includes(f);
    return node.children.some((c) => this.visible(c));
  }
}

/** Where a feeder can be drawn (backend ``feeder_views``; older servers without the flags: by mode). */
export function availability(f: TreeNode): Availability {
  const map = f.has_map ?? f.mode !== 'schematic';
  const sld = f.has_sld ?? true;
  return map && sld ? 'both' : map ? 'map' : 'sld';
}

/** Copy of the tree with only the feeders that pass ``keep``; branches without such feeders are dropped. */
export function prune(nodes: TreeNode[], keep: (feeder: TreeNode) => boolean): TreeNode[] {
  return nodes.flatMap((n) => {
    if (n.level === 'feeder') return keep(n) ? [n] : [];
    const children = prune(n.children, keep);
    return children.length ? [{ ...n, children }] : [];
  });
}
