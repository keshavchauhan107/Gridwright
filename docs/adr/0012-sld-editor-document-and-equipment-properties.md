# ADR 0012: The SLD is the editor's `DiagramFile`; device properties come from the equipment library

Status: accepted (2026-11-12). Supersedes the document model of [ADR 0011](0011-sld-diagram-document.md) (its
decision that the SLD is a separate document in `SLD-GRID` stands).

## Context
On 2026-11-10 the React library sldeditor 0.33.1 was ported to Angular as a trial (`sld-editor/`, package
`ngx-sldeditor`): same data model (`DiagramFile`), same tools and rules, new design. On 2026-11-12 the product owner
asked for "a complete transformation":

- fuse that editor with the Schematic view, replacing the JointJS canvas;
- map SLD symbols to the equipment library: a symbol has no properties of its own; properties come from the
  equipment record, and whether one can be edited depends on what kind of property it is (a manufacturer's value
  cannot be changed; a setting such as a transformer's taps can);
- remove the trial folder and build on the library;
- update the `.nahb` data model and documents, and make the networks already in the database work with the new model;
- make gridwright-vision write the JSON the editor expects.

What we had:

- Two diagram models: `gridplan.sld` 1.0 (`SldDiagram`: 13 kinds as 40×40 boxes with centre positions) and the
  editor's `DiagramFile` (118 library symbols with their own pins, placements at the symbol hotspot, wires as two
  ends, annotations, sheets). The kind table was copied by hand into the backend, the frontend and gridwright-vision.
- The SLD view could only move symbols; adding or removing equipment went through a separate tool rail.
- Device properties were the device's own fields plus a free `attributes` dict. Library parameters were shown but
  nothing said which values belong to the equipment type and which to the installed device.

## Decision
1. **One drawing format.** The SLD document is the editor's `DiagramFile` with three additive extensions:
   `meta.gridplan` (format, feeder, revision, source, optional underlay), `ref` on elements, buses, junctions and
   wires (the network object drawn), and `equipment` on elements (the library key). Contract:
   [`docs/sld-document.md`](../sld-document.md). `gridplan.sld` 1.0 is retired; it is read only to convert.
2. **The network remains the electrical truth.** Topology, equipment, map geometry, rules and CIM stay on
   `FeederNetwork`. The diagram is rendered from it (`gridwright.sld.render`) and edits made in the editor are mapped
   back to network commands (`gridwright.sld.sync`), so audit, undo and validation are the same for every edit path.
   Invariant: rendering a network and planning the result back yields no change.
3. **One symbol catalogue.** `docs/nahb-schema/sld-symbols.json` is generated from the editor's element library and
   vendored by the backend and gridwright-vision under drift tests. Symbols with no network device type (CT, PT, arrester,
   earth, meters, relays) are drawing-only: kept in the diagram, transparent to the network.
4. **Properties are library-driven and classed.** `gridwright.domain.properties` lists, per equipment type,
   **nameplate** properties (read from the library record, read-only on a device) and **settings** (per device,
   stored in `Device.attributes["settings"]`, editable, with defaults). `update_device` gains `settings`; writing a
   nameplate key is rejected.
5. **The library lives in the app.** `ngx-sldeditor` moves to `frontend/projects/ngx-sldeditor` and is consumed from
   source. The standalone `sld-editor/` workspace and its demo are removed. `@joint/core` is removed.
6. **Existing data converts on read.** `sld_diagram` gets a `document` column (migration 0007). A row or a `.nahb`
   1.1 entry in the old format is rendered into the new one the first time it is read: automatic and sketch layouts
   are laid out again, user placements are carried over. `.nahb` becomes 1.2.0.

## Alternatives considered
- **Keep `SldDiagram` and convert at the API edge.** Leaves two models and three kind tables to keep in step, and
  the editor's annotations, sheets and drawing-only symbols would have nowhere to live.
- **Make the diagram the electrical truth** (derive the network from the drawing only). The map, section lengths,
  the rule book, CIM export and the agents all work on `FeederNetwork`; feeders without a drawing would have no
  model. Rejected.
- **Embed equipment parameters in each element** (the editor's `params`). Copies library values into every drawing,
  so a library correction would not reach existing diagrams, and nothing would stop a nameplate value being edited.
  `params` on a ref'd element are display values only, rewritten on every render.
- **Use the original React package through a wrapper.** Two UI frameworks in one app, no access to the inspector
  for the equipment panel, and no way to add the `ref` handling to copy/paste.

## Consequences
- The Schematic view gains everything the editor has (free placing and wiring, annotations, sheets, SVG/PNG/DXF
  export, health checks) and the planner edits the network by drawing.
- Diagram ↔ network mapping is now the critical piece. It is covered by the round-trip invariant on every training
  feeder and by a test per kind of edit.
- Several feeders are shown as panes: the active one in the editor, the others as read-only viewers (the editor's
  store is a singleton). A single canvas with several editable feeders is not offered any more.
- Old API clients of `GET /feeders/{code}/sld` break (new response shape); the only client is the app.
- The legacy columns of `sld_diagram` stay until every row has been read once; a later migration drops them.
