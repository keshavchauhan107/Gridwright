"""From networks to spans: which conductors run from support to support, in which direction, on which side.

A *circuit* is the medium-voltage network of a feeder, the low-voltage network of a transformer or a high-voltage line.
Its spans are directed away from the source, and spans that continue each other over a support form a *run*. The
conductors of a run stay on one side of the line from end to end, also where the line turns.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from gridwright_3d.supports import Support

Point = tuple[float, float, float]


@dataclass(slots=True)
class Span:
    """The conductors between two supports, ``a`` on the side of the source."""

    feature: int
    circuit: int
    a: int
    b: int
    node_a: str
    node_b: str
    phases: str
    arrangement: str  # vertical | triangular | horizontal | compact | rack | bundle | high
    diameter: float
    length: float = 0.0
    yaw: float = 0.0  # direction from a to b
    turn: int = 0  # +1: the conductors' side is on the right, looking from a to b; -1: on the left
    ends: tuple[dict[str, Point], dict[str, Point]] = field(default_factory=lambda: ({}, {}))

    def support(self, end: int) -> int:
        return self.b if end else self.a

    def node(self, end: int) -> str:
        return self.node_b if end else self.node_a

    def out(self, end: int) -> float:
        """Direction in which the span leaves the support at an end."""
        return self.yaw + math.pi if end else self.yaw

    @property
    def side(self) -> float:
        """Direction of the side the conductors hang on."""
        return self.yaw - self.turn * math.pi / 2


@dataclass(slots=True)
class Circuit:
    name: str
    feeder: str  # empty for a high-voltage line
    voltage: str  # hv | mv | lv
    spans: list[Span] = field(default_factory=list)
    kv: float = 0.0  # 0 if it is not known
    order: str = "BAC"  # its phases from the highest conductor to the lowest, the same on all of its structures


@dataclass(slots=True)
class Joint:
    """One or two span ends that one crossarm or bracket holds."""

    circuit: int
    node: str
    ends: list[tuple[Span, int]]
    bend: float = math.pi  # how far two spans are from a straight line; a single end counts as fully bent


def angle(a: float, b: float) -> float:
    """Smallest angle between two directions, 0 to pi."""
    return abs((a - b + math.pi) % (2 * math.pi) - math.pi)


def directed(edges: Sequence[tuple[str, str]], starts: Iterable[str]) -> list[tuple[int, bool]]:
    """Edges in the order a source feeds them, each with whether it is fed from its second node."""
    at: dict[str, list[int]] = defaultdict(list)
    for i, (u, v) in enumerate(edges):
        at[u].append(i)
        at[v].append(i)
    order: list[tuple[int, bool]] = []
    used = [False] * len(edges)
    seen: set[str] = set()
    for start in [*starts, *(u for u, _ in edges)]:  # parts without a source start anywhere
        if start in seen or start not in at:
            continue
        seen.add(start)
        queue = deque([start])
        while queue:
            node = queue.popleft()
            for i in at[node]:
                if used[i]:
                    continue
                used[i] = True
                u, v = edges[i]
                order.append((i, u != node))
                other = v if u == node else u
                if other not in seen:
                    seen.add(other)
                    queue.append(other)
    return order


def measure(spans: Iterable[Span], supports: list[Support]) -> None:
    for s in spans:
        a, b = supports[s.a], supports[s.b]
        dx, dy = b.x - a.x, b.y - a.y
        s.length, s.yaw = math.hypot(dx, dy), math.atan2(dy, dx)


def joints(ends: list[tuple[Span, int]], pair_max: float) -> list[Joint]:
    """The spans of one circuit at a support: those that continue each other in pairs, the others alone."""
    candidates = sorted(
        (bend, i, j)
        for i, (s, e) in enumerate(ends)
        for j, (t, f) in enumerate(ends[:i])
        if s.node(e) == t.node(f)
        and s.arrangement == t.arrangement
        and (bend := math.pi - angle(s.out(e), t.out(f))) <= pair_max
    )
    left = set(range(len(ends)))
    found: list[Joint] = []
    for bend, i, j in candidates:
        if i in left and j in left:
            left -= {i, j}
            first, second = sorted((ends[i], ends[j]), key=lambda x: -x[1])  # the incoming span first
            found.append(Joint(first[0].circuit, first[0].node(first[1]), [first, second], bend))
    return found + [Joint(ends[i][0].circuit, ends[i][0].node(ends[i][1]), [ends[i]]) for i in sorted(left)]


def choose_sides(
    circuits: list[Circuit], at_support: dict[int, list[Joint]], reference: dict[int, list[float]], *, together: bool
) -> None:
    """Give every span its side. Runs keep to one side; which one is decided by ``reference``, the sides already taken
    at each support: a run avoids them, or joins them if ``together``. Adds what it decides to ``reference``."""
    links: dict[int, list[tuple[Span, bool]]] = defaultdict(list)
    for held in at_support.values():
        for j in held:
            if len(j.ends) == 2:
                (s, _), (t, _) = j.ends
                same = angle(s.yaw, t.yaw) < math.pi / 2
                links[id(s)].append((t, same))
                links[id(t)].append((s, same))
    for circuit in circuits:
        for first in circuit.spans:
            if first.turn:
                continue
            first.turn = 1
            run, queue = [first], [first]
            while queue:
                s = queue.pop()
                for t, same in links[id(s)]:
                    if not t.turn:
                        t.turn = s.turn if same else -s.turn
                        run.append(t)
                        queue.append(t)
            score = sum(math.cos(taken - s.side) for s in run for end in (s.a, s.b) for taken in reference.get(end, ()))
            if (score > 0) is not together and abs(score) > 1e-9:
                for s in run:
                    s.turn = -s.turn
            for s in run:
                for end in (s.a, s.b):
                    reference.setdefault(end, []).append(s.side)
