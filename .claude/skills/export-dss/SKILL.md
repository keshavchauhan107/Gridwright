---
name: export-dss
description: "Export a feeder to an OpenDSS script, compile-check it, and list every assumption."
---

# export-dss

Usage: `/export-dss <feeder code or network.json> [--library library.json] [--out file.dss]`

Read gridwright-study/AGENTS.md from the repository root. Run commands and resolve relative paths in gridwright-study/.

Steps:

1. Obtain the network and the equipment items it references (file or main app API, see
   `docs/integration/main-app.md`).
2. Run `uv run gridwright-study export <network> --library <library> --out <file.dss> --check`.
3. Report: element counts per DSS class (Line, LineCode, Transformer, Load, Capacitor, Fuse, Recloser, Relay,
   RegControl), isolated buses, zero-impedance elements, buses without base voltage, and the assumptions list
   grouped by field (how many elements used a default impedance, transformer reactance, fault level...).
4. If `--check` fails, hand the script and the report to the `dss-exporter` agent and come back with the fix.
5. Never commit `.dss` files produced from the user's real feeders; they go to `var/` (ignored).
