"""The vocabulary bias used for the measurements in docs/models.md.

It stands in for what the main app builds from its catalogue (design section 5): the catalogue's `vocabulary`, a
feeder name and one generic sentence. On purpose it does not contain the test sentences themselves.
"""

from __future__ import annotations

HOTWORDS = [
    "busbar",
    "feeder",
    "breaker",
    "circuit breaker",
    "isolator",
    "RMU",
    "CT",
    "PT",
    "11 kV",
    "transformer",
    "fuse",
    "recloser",
    "sectionaliser",
    "schematic",
    "load flow",
    "hosting capacity",
    "overlay",
    "hierarchy",
    "Ashbrook",
]
PROMPT = (
    "Voice commands for a power distribution network planning app. Terms: feeder, busbar, circuit breaker, "
    "isolator, RMU, transformer, load flow, schematic, overlay, hierarchy panel, Ashbrook."
)
