"""Where the fuses of a feeder belong.

The BDGD gives a pole two connection points per feeder, ``P`` and ``P_S`` (the far side of the devices on it), and
hangs every line of the pole on one or the other. For fuses the choice is unreliable: the trunk is often on the
fused side and the small branch on the unfused one, which would put a 6 A link in front of half a feeder. Three
other facts in the data settle it:

* a fuse usually carries the id of the transformer it protects (``FT100_DP_7`` for transformer ``FT100``);
* the rating of the link, against the full-load current of what hangs behind it;
* the transformer's own record names its fuse link.

So the closed fuses are lifted out, the feeder is traced without them, and each is put back in front of

1. its transformer, when that stands on the same pole;
2. the branch of the pole that leads to its transformer;
3. the branch the source gives it, when the link can carry that branch;
4. otherwise the largest free branch on the pole that the link can carry and whose phases the fuse covers.

A fuse with no such branch stays as a stub on its pole. Changed fuses are reported as ``FUSE_REPLACED``.
"""

from __future__ import annotations

import heapq
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gridwright_etl.sources.bdgd.network import Edge

#: Installed transformer current a link is taken to carry, in multiples of its rating: transformers rarely reach
#: half their rating together, and a link carries about 1.5 times its rating for good.
MAX_OVERLOAD = 4.0
_SUFFIX = re.compile(r"_DP_\d+$")


@dataclass(frozen=True)
class Fuse:
    edge: Edge
    amps: float | None

    @property
    def protects(self) -> str:
        """Id of the transformer the fuse is named after, if there is one."""
        return _SUFFIX.sub("", self.edge.id)


@dataclass
class Placement:
    edges: list[Edge]  # the network without the fuses that went to a transformer
    rename: dict[str, str] = field(default_factory=dict)  # far side of a pole -> the pole's point
    on_transformer: dict[str, list[Fuse]] = field(default_factory=lambda: defaultdict(list))
    changed: list[str] = field(default_factory=list)
    idle: list[str] = field(default_factory=list)


@dataclass
class _Tree:
    parent: dict[str, tuple[str, Edge]]  # node -> (upstream node, edge)
    order: list[str]

    def children(self) -> dict[str, list[tuple[str, Edge]]]:
        out: dict[str, list[tuple[str, Edge]]] = defaultdict(list)
        for node in self.order[1:]:
            up, edge = self.parent[node]
            out[up].append((node, edge))
        return out


def _tree(edges: Iterable[Edge], start: str, cost: Callable[[Edge], float]) -> _Tree:
    adjacent: dict[str, list[Edge]] = defaultdict(list)
    for e in edges:
        if not e.open:
            adjacent[e.a].append(e)
            adjacent[e.b].append(e)
    tree = _Tree({}, [])
    heap: list[tuple[float, int, str, str, Edge | None]] = [(0.0, 0, start, "", None)]
    seen: set[str] = set()
    n = 0
    while heap:
        far, _, node, up, edge = heapq.heappop(heap)
        if node in seen:
            continue
        seen.add(node)
        tree.order.append(node)
        if edge is not None:
            tree.parent[node] = (up, edge)
        for e in adjacent[node]:
            nxt = e.other(node)
            if nxt not in seen:
                n += 1
                heapq.heappush(heap, (far + cost(e), n, nxt, node, e))
    return tree


def place_fuses(
    edges: list[Edge],
    fuses: list[Fuse],
    transformers: dict[str, tuple[str, float]],
    start: str,
    cost: Callable[[Edge], float],
) -> Placement:
    """Put every closed fuse in front of what it protects.

    ``edges`` are the elements without the closed fuses, ``transformers`` gives each transformer's connection point
    and full-load current.
    """
    out = Placement(edges=[])
    # A pole whose two points are joined by fuses alone is one point once the fuses are lifted out.
    bridged = {frozenset((e.a, e.b)) for e in edges}
    for f in fuses:
        pair = frozenset((f.edge.a, f.edge.b))
        if pair not in bridged and len(pair) == 2:
            near, far = sorted(pair, key=lambda n: (n.endswith("_S"), n))
            out.rename[far] = near
    name = out.rename.get
    far_side = {(e.id, name(n, n)) for e in edges for n in (e.a, e.b) if n in out.rename}
    plain = [replace(e, a=name(e.a, e.a), b=name(e.b, e.b)) for e in edges]
    at = {t: (name(node, node), amps) for t, (node, amps) in transformers.items()}

    tree = _tree(plain, start, cost)
    children = tree.children()
    amps: dict[str, float] = defaultdict(float)  # at and beyond a node
    for node, full_load in at.values():
        amps[node] += full_load
    for node in reversed(tree.order[1:]):
        amps[tree.parent[node][0]] += amps[node]

    by_transformer: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for t, (node, full_load) in at.items():
        by_transformer[node].append((t, full_load))
    taken: set[str] = set()  # edges and transformers already behind a fuse
    placed: dict[str, list[Edge]] = {}  # fuse -> branches behind it

    def fits(f: Fuse, current: float) -> bool:
        return f.amps is None or current <= MAX_OVERLOAD * f.amps

    def covers(f: Fuse, e: Edge) -> bool:
        """A fuse on one phase cannot feed a branch with more phases."""
        return e.phases <= f.edge.phases or not f.edge.phases

    def point(f: Fuse) -> str:
        """The pole's point the fuse hangs from: the one nearer the source."""
        ends = [name(f.edge.a, f.edge.a), name(f.edge.b, f.edge.b)]
        known = [n for n in tree.order if n in ends] if ends[0] != ends[1] else ends
        return known[0] if known else ends[0]

    def towards(transformer: str, x: str) -> Edge | None:
        node = at[transformer][0]
        while node in tree.parent:
            up, edge = tree.parent[node]
            if up == x:
                return edge
            node = up
        return None

    # Fuses named after a transformer first: they leave no choice.
    rest: list[tuple[Fuse, str]] = []
    for f in sorted(fuses, key=lambda f: f.edge.id):
        x = point(f)
        own = f.protects
        if own in at and at[own][0] in (x, name(f.edge.a, f.edge.a), name(f.edge.b, f.edge.b)):
            out.on_transformer[own].append(f)
            taken.add(f"transformer:{own}")
            continue
        branch = towards(own, x) if own in at else None
        if branch is not None and branch.id not in taken and covers(f, branch):
            placed[f.edge.id] = [branch]
            taken.add(branch.id)
            continue
        rest.append((f, x))
    for f, x in rest:
        free = [(node, e) for node, e in children[x] if e.id not in taken]
        incoming = tree.parent.get(x)
        fed_far = incoming is not None and (incoming[1].id, x) in far_side
        given = [(node, e) for node, e in free if ((e.id, x) in far_side) != fed_far]
        if given and all(covers(f, e) for _, e in given) and fits(f, sum(amps[node] for node, _ in given)):
            placed[f.edge.id] = [e for _, e in given]
            taken |= {e.id for _, e in given}
            continue
        out.changed.append(f.edge.id)
        options: list[tuple[float, str, Edge | str]] = [
            (amps[node], e.id, e)
            for node, e in free
            if amps[node] > 0 and covers(f, e) and fits(f, amps[node])
        ]
        options += [
            (current, t, t)
            for t, current in by_transformer[x]
            if f"transformer:{t}" not in taken and fits(f, current)
        ]
        if not options:
            out.idle.append(f.edge.id)
            placed[f.edge.id] = []
            continue
        _, ident, best = max(options, key=lambda o: (o[0], o[1]))
        if isinstance(best, str):
            out.on_transformer[best].append(f)
            taken.add(f"transformer:{best}")
        else:
            placed[f.edge.id] = [best]
            taken.add(ident)

    # Put them back: the branch moves to a point of its own behind the fuse.
    used: set[str] = {n for e in plain for n in (e.a, e.b)}
    position = {e.id: i for i, e in enumerate(plain)}
    for f in fuses:
        if f.edge.id not in placed:
            continue
        x = point(f)
        far = next((n for n in (f.edge.a, f.edge.b) if n in out.rename), f"{x}_S")
        behind = far if far not in used else f"{far}_{f.edge.id}"
        used.add(behind)
        for branch in placed[f.edge.id]:
            i = position[branch.id]
            e = plain[i]
            plain[i] = replace(e, a=behind if e.a == x else e.a, b=behind if e.b == x else e.b)
        plain.append(replace(f.edge, a=x, b=behind))
    out.edges = plain
    return out
