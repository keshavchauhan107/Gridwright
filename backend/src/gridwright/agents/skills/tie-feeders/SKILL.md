---
name: tie-feeders
description: Connect two feeders with a normally-open point.
tools: feeder_summary, edit_feeder, validate_feeder
---
# Tie two feeders

A tie is a section from a node of feeder A to a node shared with feeder B, carrying a switch in the OPEN
state (`state: open`, `phase: NONE`). Both feeders list the shared node. Never close a tie without opening
another switch on the loop: rule TOPO-003 requires radial operation. After the edit, validate both feeders;
TIE-001 confirms the open point leads to the other feeder.
