---
name: size-protection
description: Choose fuses and breakers for transformers and feeders.
tools: search_equipment, recommend_equipment, validate_feeder, auto_fix
---
# Size protection

- Feeder breaker at the source: 11KV_3P_1250A (PROT-001).
- Transformer fuse: rated 1.5x to 3x the transformer primary full-load current (PROT-003).
  - 1P 25 kVA at 6.35 kV: 3.9 A, so 11KV_3P_10A (2.5x) is correct.
  - 3P 400 kVA at 11 kV: 21 A, so a 10 A fuse is too small; use a breaker or a 40-63 A fuse if the library has one.
- Every transformer needs dedicated protection within its own or the feeding section (PROT-002).
- `auto_fix` applies PROT-003 replacements automatically; re-run `validate_feeder` afterwards.
