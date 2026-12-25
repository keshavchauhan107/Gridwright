---
name: reuse-design
description: Build a feeder in the style of an existing one ("like feeder X").
tools: similar_feeders, feeder_summary, create_feeder
---
# Reuse a design

Find the reference with `hierarchy_search` or `similar_feeders`, then call `create_feeder` with
`like_feeder=<code>`. The archetype copies the DT strategy, DT count, RMU count, trunk cable and length;
any value the user states (load, DT count, destination) overrides the archetype.
