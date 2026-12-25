// Electrical single-line symbols (IEC-style) used as map icons and in the network tools rail.
// Each symbol is drawn in a 48x48 box with `currentColor` strokes.

export type ToolBehaviour =
  | 'substation' // click on the map: create a substation (grid source)
  | 'node' // click: add a node to the active feeder
  | 'line' // click a start node, then the end point: add a section with a conductor
  | 'device' // click a section: put a device on it
  | 'load'; // click a node: add a load branch

export interface ToolDef {
  id: string;
  label: string;
  group: string;
  behaviour: ToolBehaviour;
  deviceType?: string; // Gridwright DeviceType created by the tool
  equipmentType?: string; // library catalogue to choose equipment from
  equipmentRole?: string; // key in meta.typical_equipment (default choice)
  phases?: number; // filter for the equipment list
  location?: 'from' | 'to' | 'body';
  hint: string;
  svg: string;
}

export interface ToolGroup {
  id: string;
  label: string;
  icon: string;
  tools: ToolDef[];
}

const s = (body: string) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;

export const SYMBOLS: Record<string, string> = {
  grid: s('<rect x="8" y="4" width="32" height="30"/><path d="M8 4l32 30M40 4L8 34M24 4v30M8 19h32" stroke-width="2"/><path d="M24 34v12"/>'),
  bus: s('<rect x="20" y="4" width="8" height="40" fill="currentColor"/>'),
  node: s('<circle cx="24" cy="24" r="5" fill="currentColor"/>'),
  busbar: s('<path d="M4 24h40"/><rect x="14" y="19" width="20" height="10" fill="currentColor"/>'),
  cable: s('<path d="M24 2v12l-6 3 12 4-12 4 12 4-12 4 6 3v12"/>'),
  overhead: s('<path d="M24 2v12M24 34v12"/><rect x="18" y="14" width="12" height="20"/>'),
  tap: s('<path d="M24 2v12l-6 3 12 4-12 4 12 4-12 4 6 3v12"/><text x="34" y="14" font-size="11" fill="currentColor" stroke="none" font-family="Arial">1</text>'),
  breaker: s('<path d="M24 2v12M24 34v12"/><rect x="14" y="14" width="20" height="20"/>'),
  switch: s('<path d="M24 2v14M24 34v12"/><circle cx="24" cy="34" r="2" fill="currentColor"/><path d="M24 34l12-16"/>'),
  fuse: s('<path d="M24 2v10M24 36v10"/><rect x="17" y="12" width="14" height="24" rx="1"/><path d="M24 12v24"/>'),
  recloser: s('<path d="M24 2v10M24 36v10"/><circle cx="24" cy="24" r="12"/><path d="M20 30V18h5a4 4 0 0 1 0 8h-5M25 26l4 4"/>'),
  sectionalizer: s('<path d="M24 2v12M24 34v12"/><rect x="14" y="14" width="20" height="20"/><path d="M29 18h-7a3 3 0 0 0 0 6h4a3 3 0 0 1 0 6h-7"/>'),
  tie: s('<path d="M4 24h12M32 24h12"/><circle cx="16" cy="24" r="2" fill="currentColor"/><path d="M16 24l14-10" stroke-dasharray="3 3"/>'),
  dt1p: s('<path d="M24 0v6M24 42v6"/><circle cx="24" cy="16" r="10"/><circle cx="24" cy="30" r="10"/>'),
  dt3p: s('<path d="M24 0v6M24 42v6"/><circle cx="24" cy="16" r="10"/><circle cx="24" cy="30" r="10"/><path d="M24 12v4l-3 3M24 16l3 3M20 33h8l-4-6z" stroke-width="1.8"/>'),
  regulator: s('<path d="M24 0v10M24 38v10"/><circle cx="24" cy="24" r="14"/><path d="M14 34L34 14M34 14h-6M34 14v6"/>'),
  load: s('<path d="M24 2v26"/><path d="M14 28l10 16 10-16z" fill="currentColor"/>'),
  customer: s('<path d="M8 22L24 8l16 14"/><path d="M12 20v20h24V20"/><path d="M21 40V30h6v10"/>'),
  capacitor: s('<path d="M24 2v18M24 28v18M12 20h24M12 28h24"/>'),
  // DER hang from their node like the load: a stem down to the symbol
  pv: s('<path d="M24 2v10"/><rect x="8" y="12" width="32" height="24"/><path d="M8 36l32-24"/><path d="M27 31h9M31.5 26.5v9" stroke-width="2"/>'),
  bess: s('<path d="M24 2v12"/><rect x="8" y="14" width="32" height="22" rx="2"/><path d="M15 21v8M33 21v8M19 23v4M29 23v4" stroke-width="2"/><path d="M40 21h3v8h-3"/>'),
  generator: s('<path d="M24 2v8"/><circle cx="24" cy="28" r="16"/><path d="M30 22a8 8 0 1 0 1 9h-6" stroke-width="2.2"/>'),
};

const SUBSTATION = 'Click on the map to place it; the sub-division can be assigned later';
const ON_SECTION = 'Click a section of the active feeder';
const LINE = 'Click a start node, then the end point (keep clicking to continue the line)';

export const TOOL_GROUPS: ToolGroup[] = [
  {
    id: 'source', label: 'Substation', icon: 'grid', tools: [
      { id: 'grid', label: 'Grid substation', group: 'source', behaviour: 'substation', hint: SUBSTATION, svg: SYMBOLS['grid'] },
    ],
  },
  {
    id: 'lines', label: 'Lines & cables', icon: 'cable', tools: [
      { id: 'cable', label: '3-phase cable', group: 'lines', behaviour: 'line', deviceType: 'cable', equipmentType: 'cable', phases: 3, equipmentRole: 'trunk_cable_3p', hint: LINE, svg: SYMBOLS['cable'] },
      { id: 'tap', label: '1-phase tap cable', group: 'lines', behaviour: 'line', deviceType: 'cable', equipmentType: 'cable', phases: 1, equipmentRole: 'tap_cable_1p', hint: LINE, svg: SYMBOLS['tap'] },
      { id: 'overhead', label: 'Overhead line', group: 'lines', behaviour: 'line', deviceType: 'overhead_line', equipmentType: 'overhead_line', equipmentRole: 'trunk_overhead', hint: LINE, svg: SYMBOLS['overhead'] },
      { id: 'busbar', label: 'Busbar jumper', group: 'lines', behaviour: 'line', deviceType: 'overhead_line', equipmentType: 'overhead_line', equipmentRole: 'busbar_jumper', hint: LINE, svg: SYMBOLS['busbar'] },
    ],
  },
  {
    id: 'switchgear', label: 'Switchgear & protection', icon: 'breaker', tools: [
      { id: 'breaker', label: 'Circuit breaker', group: 'switchgear', behaviour: 'device', deviceType: 'breaker', equipmentType: 'breaker', equipmentRole: 'feeder_breaker', location: 'from', hint: ON_SECTION, svg: SYMBOLS['breaker'] },
      { id: 'switch', label: 'Switch (RMU way)', group: 'switchgear', behaviour: 'device', deviceType: 'switch', equipmentType: 'switch', equipmentRole: 'rmu_switch', location: 'from', hint: ON_SECTION, svg: SYMBOLS['switch'] },
      { id: 'fuse', label: 'Fuse', group: 'switchgear', behaviour: 'device', deviceType: 'fuse', equipmentType: 'fuse', equipmentRole: 'dt_fuse', location: 'from', hint: ON_SECTION, svg: SYMBOLS['fuse'] },
      { id: 'recloser', label: 'Recloser', group: 'switchgear', behaviour: 'device', deviceType: 'recloser', equipmentType: 'recloser', location: 'from', hint: ON_SECTION, svg: SYMBOLS['recloser'] },
      { id: 'sectionalizer', label: 'Sectionalizer', group: 'switchgear', behaviour: 'device', deviceType: 'sectionalizer', equipmentType: 'sectionalizer', location: 'from', hint: ON_SECTION, svg: SYMBOLS['sectionalizer'] },
      { id: 'tie', label: 'Open tie point', group: 'switchgear', behaviour: 'device', deviceType: 'switch', equipmentType: 'switch', equipmentRole: 'rmu_switch', location: 'to', hint: 'Click the section that ties to the neighbouring feeder', svg: SYMBOLS['tie'] },
    ],
  },
  {
    id: 'transformers', label: 'Transformers', icon: 'dt1p', tools: [
      { id: 'dt1p', label: 'Distribution transformer 1P', group: 'transformers', behaviour: 'device', deviceType: 'transformer', equipmentType: 'transformer', phases: 1, equipmentRole: 'dt_1p', location: 'to', hint: ON_SECTION, svg: SYMBOLS['dt1p'] },
      { id: 'dt3p', label: 'Distribution transformer 3P', group: 'transformers', behaviour: 'device', deviceType: 'transformer', equipmentType: 'transformer', phases: 3, equipmentRole: 'dt_3p', location: 'to', hint: ON_SECTION, svg: SYMBOLS['dt3p'] },
      { id: 'regulator', label: 'Voltage regulator', group: 'transformers', behaviour: 'device', deviceType: 'regulator', equipmentType: 'regulator', location: 'body', hint: ON_SECTION, svg: SYMBOLS['regulator'] },
    ],
  },
  {
    id: 'loads', label: 'Loads & compensation', icon: 'load', tools: [
      { id: 'load', label: 'Spot load', group: 'loads', behaviour: 'load', hint: 'Click a node to connect the load', svg: SYMBOLS['load'] },
      { id: 'customer', label: 'Customer', group: 'loads', behaviour: 'load', hint: 'Click a node to connect the customer', svg: SYMBOLS['customer'] },
      { id: 'capacitor', label: 'Shunt capacitor', group: 'loads', behaviour: 'device', deviceType: 'shunt_capacitor', equipmentType: 'shunt_capacitor', location: 'to', hint: ON_SECTION, svg: SYMBOLS['capacitor'] },
    ],
  },
  {
    id: 'nodes', label: 'Nodes & buses', icon: 'node', tools: [
      { id: 'node', label: 'Node', group: 'nodes', behaviour: 'node', hint: 'Click on the map to add a node', svg: SYMBOLS['node'] },
      { id: 'bus', label: 'Bus', group: 'nodes', behaviour: 'node', hint: 'Click on the map to add a bus node', svg: SYMBOLS['bus'] },
    ],
  },
];

export const TOOLS: ToolDef[] = TOOL_GROUPS.flatMap((g) => g.tools);

/** Map icon for each Gridwright device type. */
export const DEVICE_ICONS: Record<string, string> = {
  breaker: 'breaker',
  switch: 'switch',
  fuse: 'fuse',
  recloser: 'recloser',
  sectionalizer: 'sectionalizer',
  transformer: 'dt1p',
  spot_load: 'load',
  shunt_capacitor: 'capacitor',
  regulator: 'regulator',
  pv: 'pv',
  bess: 'bess',
  generator: 'generator',
  source: 'grid',
  cable: 'cable',
  tie: 'tie',
};
