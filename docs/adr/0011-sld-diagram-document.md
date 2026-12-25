# ADR 0011: The single-line diagram is a separate document in its own coordinate system

Status: accepted (2026-10-28)

## Context
The product owner found the Schematic view unusable for planning. It was MapLibre drawing a tidy tree of the
network's nodes on a blank style, which read as the electrical hierarchy, not a single-line diagram. They asked for
four things, pointing at smartsld.com/editor and a diagram it exports:
- a real SLD drawn on a grid;
- the digital SLD superimposed on imported drawings, with wires traced continuously, so a wrong reading is quick to fix;
- different schemas for the map and the SLD, with database tables for the coordinate systems;
- a proper graph library in the frontend.

What we found:
- A node held a single `schematic_xy` point. That cannot say where a symbol sits, how it is turned, how long a busbar
  is, or how a wire bends.
- SmartSLD's diagram model has `elements` (kind), a `layout` map (position, rotation, scale), `junctions`, `buses`
  (position, span, rotation) and `wires`. A wire's ends are terminals such as `T1.t1` or a busbar or junction id. Its
  React bundle shows a 20-unit snap grid and IEC 60617 symbols taken from QElectroTech, each with terminals facing
  n/s/e/w. It stores positions and wire ends; the editor computes wire geometry ("wires route themselves").
- Map positions (`Node.lonlat`, `Section.vertices`) are read by section lengths, geographic routing, the builder,
  the rules and the importers. Each node also needs a map position for the overview query.

## Decision
- **The SLD is its own document.** `gridwright.sld.model.SldDiagram` is published as `sld.schema.json`, alongside
  `network.schema.json`. It holds:
  - `elements`: symbols for every non-conductor device and the source, with `kind`, `ref`, `at`, `rot`, `flip` and
    `scale`;
  - `buses` and `junctions`, one per network node;
  - `wires`: their ends (terminal, busbar or junction), their section, and their `route` bend points;
  - an optional `underlay` image.

  Items refer to the network only by id. The network stays the truth about what exists and how it is connected;
  the diagram says only where things are drawn.
- **Two coordinate systems, recorded in the database.**
  - `coordinate_system` lists `EPSG:4326`, used by the map (node lon/lat and section vertices), and `SLD-GRID`
    (diagram units, y pointing down, grid 20).
  - `feeder.map_crs` names the coordinate system of the map columns.
  - `sld_diagram` stores one diagram per feeder (revision, source, JSONB parts, underlay).
  - `node.schematic_x/y` are dropped (migration 0006).
- **Reconcile on read.** Network edits come from the map tools, the agent and imports. The diagram follows them
  through `reconcile`:
  - an automatic diagram is laid out again;
  - a placed diagram keeps everything it already has;
  - new items are placed next to their nearest placed neighbour.

  The result is stored, so a diagram is always drawn from stored coordinates. Saves carry the revision; a stale
  save gets a 409.
- **Layouts.**
  - Automatic: an orthogonal tidy tree with busbars over the branches, and CYME-ordered strings of symbols.
  - From a drawing: symbols at their drawn positions, turned to their drawn terminals; wires along the traced ink;
    the drawing as underlay at 0.5 units per pixel. Used by the sketch import and by gridwright-vision.
- **Frontend.** JointJS (`@joint/core` 4.3, MPL-2.0) draws the SLD, lazy-loaded.
  - Symbol ports are the terminals; links have jump-overs at crossings; the paper has a snap grid.
  - Wires use a custom router that leaves and enters terminals along their axis. The built-in obstacle-avoiding
    router looped wires around symbols.
  - Editing writes the diagram back.
- **Files.** `.nahb` 1.1.0 adds `diagrams/<feeder>.sld.json`. A 1.0 node's `schematic_xy` is dropped on read.

## Alternatives considered
- **Keep a point per node and lay the symbols out on the fly.** Rejected: it cannot keep a planner's layout or the
  drawn geometry. That was the complaint.
- **Normalised tables per element and wire.** Rejected: the diagram is loaded and saved whole, never queried per
  element. One JSONB row per feeder is a single round trip on the remote database.
- **Other libraries.**
  - Cytoscape.js: a network viewer, with no ports or orthogonal wiring.
  - AntV X6 (MIT): close to JointJS, with a smaller ecosystem.
  - maxGraph (draw.io core): still 0.x.
  - React Flow: React only.
  - GoJS: commercial.
- **Move the map out of the network into a map document too.** Deferred. Lengths, routing, the builder and the
  geographic rules all read node and section positions. The map is the network's geographic truth, so it stays in
  `EPSG:4326` on nodes and sections, with its coordinate system recorded in `feeder.map_crs`. This can be revisited
  if non-WGS84 map sources are needed.

## Consequences
- The Schematic view is a real, editable SLD. An imported feeder opens over its drawing ("As drawn" rebuilds it).
  *Superseded 2026-11-02:* the SLD view always shows a clean automatic layout; the drawing and the SLD over it
  appear only in the sketch review (approval stores `auto_layout`; "As drawn" and `/sld/redraw` were removed).
- Symbol boxes and terminals are duplicated in backend `KINDS`, frontend `sld-symbols.ts` and gridwright-vision. Tests pin
  each copy, so all three must change together.
- The agent and the map tools never touch the diagram; its first read after an edit places the new items.
- Layout edits have no undo yet; they are only kept as revisions.
