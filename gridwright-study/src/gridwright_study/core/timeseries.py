"""24-hour runs: one snapshot solve per hour with the load scaled by the day's shape.

The shape comes from the request (``profiles``, or ``options.profile`` as a list or a profile name) or, failing that,
``defaults/assumptions.yaml#load.daily_default`` (recorded as an assumption). Batteries are fixed loads
(``status=fixed``), so the hourly load multiplier does not scale them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from gridwright_study.config import load_defaults
from gridwright_study.core.engine import Engine, Snapshot
from gridwright_study.core.feeder import Feeder
from gridwright_study.errors import InvalidRequest


def load_shape(feeder: Feeder, options: dict[str, Any], profiles: dict[str, list[float]] | None) -> list[float]:
    """24 hourly load multipliers (1.0 = the load in the data)."""
    chosen = options.get("profile")
    values: list[float] | None = None
    if isinstance(chosen, list):
        values = [float(x) for x in chosen]
    elif isinstance(chosen, str) and profiles and chosen in profiles:
        values = [float(x) for x in profiles[chosen]]
    elif isinstance(chosen, str) and chosen in (load_defaults().get("profiles") or {}):
        values = [float(x) for x in load_defaults()["profiles"][chosen]]
    elif profiles and "load" in profiles:
        values = [float(x) for x in profiles["load"]]
    if values is None:
        values = [float(x) for x in load_defaults()["load"]["daily_default"]]
        feeder.assume(
            "feeder",
            "load_profile",
            "daily_default",
            "load.daily_default",
            "no measured daily load profile was given; a typical urban shape was used",
        )
    if len(values) == 8760:
        raise InvalidRequest("Yearly (8760) profiles are not supported yet; give 24 hourly values")
    if len(values) != 24:
        raise InvalidRequest(f"A daily profile needs 24 hourly values, got {len(values)}")
    peak = max(values)
    if peak <= 0:
        raise InvalidRequest("The daily profile has no positive value")
    return values


def run_day(engine: Engine, shape: list[float], before: Callable[[int], None] | None = None) -> list[Snapshot]:
    """Solve each hour; ``before(h)`` may change the circuit first (battery dispatch)."""
    out = []
    for h, mult in enumerate(shape):
        if before:
            before(h)
        out.append(engine.solve(mult, hour=h))
    return out
