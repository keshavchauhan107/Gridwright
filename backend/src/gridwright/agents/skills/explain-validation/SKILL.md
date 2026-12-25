---
name: explain-validation
description: Explain validation findings in planner language and fix them.
tools: validate_feeder, auto_fix, run_load_flow, search_knowledge
---
# Explain validation

Group findings by severity. For each error give: rule id, what is wrong, where (element ids), and the fix.
Errors block approval; warnings need a planner's judgement; info is advisory. Use `search_knowledge` with the
rule id for the rule text. Fixable findings (fuse size, phase continuity, lengths) can be applied with
`auto_fix`. Loading (LOAD-001/002) and voltage drop (VD-001) come from the load flow: suggest a larger trunk,
an extra feeder, or moving load to a neighbouring feeder through a tie.
