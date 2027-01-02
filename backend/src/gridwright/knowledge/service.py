"""Knowledge service: vector index + knowledge graph + hybrid (Graph RAG) retrieval + long-term memory.

Retrieval: embed the query, take the vector top-k chunks, expand one hop in the knowledge graph from the
entities those chunks reference, and re-rank everything by ``similarity + graph bonus``. Feeder archetypes
also turn into design-spec templates for requests such as "make a feeder like RIVERSIDE-6".
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import networkx as nx
from pydantic import BaseModel

from gridwright.core.logging import get_logger
from gridwright.design.spec import Construction, DtStrategy, FeederDesignSpec
from gridwright.domain.enums import DeviceType, EquipmentType
from gridwright.knowledge.cim_corpus import cim_chunks, cim_edges
from gridwright.knowledge.corpus import (
    Chunk,
    equipment_chunks,
    feeder_chunk,
    hierarchy_chunks,
    practice_chunks,
    rule_chunks,
    skill_chunks,
)
from gridwright.knowledge.embedding import Embedder, HashingEmbedder, cosine
from gridwright.knowledge.repository import (
    FileKnowledgeRepository,
    GraphEdge,
    GraphNode,
    KnowledgeRepository,
    Memory,
    StoredVector,
)
from gridwright.services.container import Services

log = get_logger(__name__)
GRAPH_BONUS = 0.1
HUB_DEGREE = 25  # do not expand through hub entities such as 'all transformers'
KIND_WEIGHT = {"cim": 0.85}
SCHEMA_KINDS = frozenset({"cim", "rule"})  # definitions; graph links surface them without a bonus


def _embed_text(c: Chunk) -> str:
    return f"{c.title}. {c.title}. {c.text[:1500]}"


def _content_hash(c: Chunk) -> str:
    return hashlib.sha256(_embed_text(c).encode("utf-8")).hexdigest()


class Hit(BaseModel):
    id: str
    kind: str
    title: str
    text: str
    score: float
    via: str = "vector"  # vector | graph
    metadata: dict[str, Any] = {}


class KnowledgeService:
    def __init__(
        self,
        services: Services,
        embedder: Embedder | None = None,
        skills_dir: Path | None = None,
        memory_path: Path | None = None,
        repository: KnowledgeRepository | None = None,
    ) -> None:
        self.services = services
        self.embedder = embedder or HashingEmbedder()
        self.skills_dir = skills_dir or Path(__file__).resolve().parents[1] / "agents" / "skills"
        self.repository: KnowledgeRepository = repository or FileKnowledgeRepository(memory_path)
        self.chunks: dict[str, Chunk] = {}
        self.vectors: dict[str, list[float]] = {}
        self.graph: nx.Graph = nx.Graph()
        self._lock = asyncio.Lock()
        self._memories_loaded = False
        self.built_at: dt.datetime | None = None

    @property
    def embedder_name(self) -> str:
        name = getattr(self.embedder, "name", None)
        return str(name or f"{type(self.embedder).__name__}-{self.embedder.dim}")

    async def _load_memories(self) -> dict[str, StoredVector]:
        """Long-term memories from the repository (once per process)."""
        stored: dict[str, StoredVector] = {}
        if not self._memories_loaded:
            for m in await self.repository.load_memories():
                self.chunks[m.chunk.id] = m.chunk
                if m.vector is not None and m.vector.vector:
                    stored[m.chunk.id] = m.vector
            self._memories_loaded = True
        return stored

    # ------------------------------------------------------------------ build
    async def build(self, *, if_missing: bool = False) -> int:
        async with self._lock:
            if if_missing and self.built_at is not None:
                # Another build (the start-up warm-up) finished while we waited for the lock.
                return len(self.chunks)
            s = self.services
            h = await s.hierarchy.get()
            library = await s.store.library()
            rules = await s.rulebook.catalogue(s.networks.params)  # the effective rule book
            chunks: list[Chunk] = [
                *rule_chunks(rules),
                *practice_chunks(s.profile),
                *hierarchy_chunks(h),
            ]
            usage: Counter[str] = Counter()
            station_names = {s.code: s.name for s in h.substations}
            names = {f.code: (f.substation_code, f.name) for f in h.feeders}
            for code, (station, name) in names.items():
                await asyncio.sleep(0)  # built at start-up: let waiting requests in between feeders
                try:
                    net = await s.store.get_network(code)
                except Exception:  # a broken feeder must not block the corpus
                    log.warning("feeder skipped in knowledge corpus", feeder=code)
                    continue
                if not net.sections:
                    continue
                for d in net.devices:
                    if d.equipment_id and d.type is not DeviceType.SPOT_LOAD:
                        usage[f"{d.type.value}:{d.equipment_id}"] += 1
                chunks.append(feeder_chunk(net, library, station, name, station_names.get(station, "")))
            chunks += equipment_chunks(library, usage)
            chunks += cim_chunks(rules)
            if self.skills_dir.is_dir():
                chunks += skill_chunks(self.skills_dir)
            stored = {**await self.repository.load_vectors(), **await self._load_memories()}
            chunks += [c for c in self.chunks.values() if c.kind == "memory"]
            name = self.embedder_name
            hashes = {c.id: _content_hash(c) for c in chunks}
            vectors: dict[str, StoredVector] = {}
            missing: list[Chunk] = []
            for c in chunks:
                old = stored.get(c.id)
                if old and old.embedder == name and (c.kind == "memory" or old.content_hash == hashes[c.id]):
                    vectors[c.id] = old
                else:
                    missing.append(c)
            embedded = await self.embedder.embed([_embed_text(c) for c in missing]) if missing else []
            for c, v in zip(missing, embedded, strict=True):
                vectors[c.id] = StoredVector(hashes[c.id], name, v)
            self.chunks = {c.id: c for c in chunks}
            self.vectors = {cid: v.vector for cid, v in vectors.items()}
            self.graph = self._build_graph(chunks, h, cim_edges(rules))
            nodes = [
                GraphNode(
                    n,
                    str(attrs.get("kind") or n.split(":", 1)[0]),
                    self.chunks[n].title if n in self.chunks else None,
                )
                for n, attrs in self.graph.nodes(data=True)
            ]
            edges = [
                GraphEdge(a, b, str(attrs.get("relation", "mentions")))
                for a, b, attrs in self.graph.edges(data=True)
            ]
            await self.repository.save_corpus(chunks, vectors, nodes, edges)
            self.built_at = dt.datetime.now(dt.UTC)
            log.info(
                "knowledge built",
                chunks=len(chunks),
                embedded=len(missing),
                graph_nodes=self.graph.number_of_nodes(),
                graph_edges=self.graph.number_of_edges(),
            )
            return len(chunks)

    def _build_graph(self, chunks: list[Chunk], h: Any, typed: list[GraphEdge]) -> nx.Graph:
        g = nx.Graph()
        equipment_by_id: dict[str, list[str]] = defaultdict(list)
        for c in chunks:
            if c.kind == "equipment" and c.metadata.get("id"):
                equipment_by_id[str(c.metadata["id"])].append(c.id)
        for c in chunks:
            g.add_node(c.id, kind=c.kind)
            for ref in c.refs:
                if ref != c.id:
                    g.add_edge(c.id, ref, relation="mentions")
                if ref.startswith("equipment:"):
                    _, etype, _eid = ref.split(":", 2)
                    g.add_edge(ref, f"etype:{etype}", relation="instance_of")
                if ref.startswith("equipment_id:"):
                    for other in equipment_by_id.get(ref.split(":", 1)[1], []):
                        g.add_edge(ref, other, relation="same_as")
        for s in h.substations:
            g.add_edge(f"substation:{s.code}", f"sub_region:{s.sub_region_code}", relation="part_of")
        for sr in h.sub_regions:
            g.add_edge(f"sub_region:{sr.code}", f"region:{sr.region_code}", relation="part_of")
        for e in typed:
            g.add_edge(e.src, e.dst, relation=e.relation, **e.properties)
        return g

    async def ensure_built(self) -> None:
        """Build once; a caller that arrives during a running build waits for it instead of rebuilding."""
        if self.built_at is None:
            await self.build(if_missing=True)

    # ------------------------------------------------------------------ retrieval
    async def search(
        self, query: str, *, k: int = 6, kinds: set[str] | None = None, graph_expand: bool = True
    ) -> list[Hit]:
        await self.ensure_built()
        [qv] = await self.embedder.embed([query])

        def weight(kind: str) -> float:
            # In mixed searches CIM definitions support, but never outrank, matching network data.
            return KIND_WEIGHT.get(kind, 1.0) if kinds is None else 1.0

        scored = sorted(
            (
                (cosine(qv, v) * weight(self.chunks[cid].kind), cid)
                for cid, v in self.vectors.items()
                if kinds is None or self.chunks[cid].kind in kinds
            ),
            reverse=True,
        )
        top = scored[: k * 2]
        results: dict[str, Hit] = {}
        for score, cid in top:
            c = self.chunks[cid]
            results[cid] = Hit(
                id=cid, kind=c.kind, title=c.title, text=c.text, score=round(score, 4), metadata=c.metadata
            )
        if graph_expand:
            seeds = [(score, cid) for score, cid in top[:k]]
            for seed_score, seed in seeds:
                if seed not in self.graph:
                    continue
                candidates: set[str] = set()
                for ref in self.graph.neighbors(seed):
                    if ref in self.chunks:  # chunk-to-chunk link, e.g. a CIM class and the rules governing it
                        candidates.add(ref)
                    if self.graph.degree(ref) <= HUB_DEGREE:
                        candidates.update(self.graph.neighbors(ref))
                for neighbour in sorted(candidates):
                    if neighbour == seed or neighbour not in self.vectors:
                        continue
                    c = self.chunks[neighbour]
                    if kinds is not None and c.kind not in kinds:
                        continue
                    bonus = 0.0 if c.kind in SCHEMA_KINDS else GRAPH_BONUS * max(seed_score, 0.0)
                    base = cosine(qv, self.vectors[neighbour]) * weight(c.kind) + bonus
                    if neighbour not in results or results[neighbour].score < base:
                        results[neighbour] = Hit(
                            id=neighbour,
                            kind=c.kind,
                            title=c.title,
                            text=c.text,
                            score=round(base, 4),
                            via="graph",
                            metadata=c.metadata,
                        )
        # Diversity: graph hits enrich but never dominate; no single kind takes over the context.
        max_graph, max_per_kind = max(1, k // 2), max(2, k // 2 + 1) if kinds is None or len(kinds) > 1 else k
        picked: list[Hit] = []
        per_kind: Counter[str] = Counter()
        graph_count = 0
        for hit in sorted(results.values(), key=lambda h: -h.score):
            if per_kind[hit.kind] >= max_per_kind or (hit.via == "graph" and graph_count >= max_graph):
                continue
            picked.append(hit)
            per_kind[hit.kind] += 1
            graph_count += hit.via == "graph"
            if len(picked) == k:
                break
        return picked

    def neighbourhood(self, node: str, depth: int = 1) -> dict[str, list[str]]:
        if node not in self.graph:
            return {}
        reach = nx.single_source_shortest_path_length(self.graph, node, cutoff=depth)
        out: dict[str, list[str]] = defaultdict(list)
        for other in reach:
            if other != node:
                out[self.graph.nodes[other].get("kind", other.split(":", 1)[0])].append(other)
        return dict(out)

    # ------------------------------------------------------------------ archetypes
    async def similar_feeders(self, query: str, k: int = 3) -> list[Hit]:
        return await self.search(query, k=k, kinds={"feeder"}, graph_expand=False)

    async def spec_like(
        self, feeder_code: str, *, substation_code: str, name: str, target_load_kva: float | None = None
    ) -> FeederDesignSpec:
        """A design spec that reproduces the style of an existing feeder."""
        s = self.services
        net = await s.store.get_network(feeder_code)
        library = await s.store.library()
        dts = net.devices_of_type(DeviceType.TRANSFORMER)

        def dt_phases(equipment_id: str | None) -> int | None:
            item = library.get(EquipmentType.TRANSFORMER, equipment_id or "")
            return item.phases if item else None

        phases = Counter(dt_phases(d.equipment_id) for d in dts)
        hvds = phases.get(1, 0) >= phases.get(3, 0)
        dt_ids = Counter(d.equipment_id for d in dts if d.equipment_id)
        metres: dict[DeviceType, Counter[str]] = {
            DeviceType.CABLE: Counter(),
            DeviceType.OVERHEAD_LINE: Counter(),
        }
        for d in net.devices:
            if d.type in metres and d.equipment_id:
                item = library.get(EquipmentType(d.type.value), d.equipment_id)
                if item and item.phases == 3 and not item.is_placeholder:
                    metres[d.type][d.equipment_id] += int(d.length_m or 0)
        kind = max(metres, key=lambda k: metres[k].total())  # what most of the feeder is built of
        trunk = [i for i, _ in metres[kind].most_common()]
        switches = len(net.devices_of_type(DeviceType.SWITCH))
        length = float(metres[kind].total())
        best_dt = next(
            (
                i
                for i, _ in dt_ids.most_common()
                if (e := library.get(EquipmentType.TRANSFORMER, i)) and not e.is_placeholder
            ),
            None,
        )
        return FeederDesignSpec(
            substation_code=substation_code,
            name=name,
            construction=Construction.OVERHEAD
            if kind is DeviceType.OVERHEAD_LINE
            else Construction.UNDERGROUND,
            dt_strategy=DtStrategy.HVDS_1P if hvds else DtStrategy.THREE_PHASE,
            dt_count=min(max(len(dts), 1), 600),
            rmu_count=min(max(switches // 2, 1), 30),
            trunk_length_m=min(max(length, 500.0), 30_000.0),
            trunk_equipment=trunk[0] if trunk else None,
            dt_equipment=best_dt,
            target_load_kva=target_load_kva,
        )

    # ------------------------------------------------------------------ long-term memory
    async def remember(
        self, text: str, *, scope: str = "user", thread_id: str | None = None, feeder: str | None = None
    ) -> str:
        await self.ensure_built()
        cid = f"memory:{uuid.uuid4().hex[:12]}"
        refs = [f"feeder:{feeder}"] if feeder else []
        chunk = Chunk(
            id=cid,
            kind="memory",
            title=f"{scope} memory",
            text=text,
            refs=refs,
            metadata={
                "scope": scope,
                "thread_id": thread_id,
                "feeder": feeder,
                "at": dt.datetime.now(dt.UTC).isoformat(),
            },
        )
        [vector] = await self.embedder.embed([text])
        self.chunks[cid] = chunk
        self.vectors[cid] = vector
        for ref in refs:
            self.graph.add_edge(cid, ref, relation="mentions")
        await self.repository.add_memory(Memory(chunk, StoredVector("", self.embedder_name, vector)))
        return cid

    async def recall(self, query: str, k: int = 3, min_score: float = 0.15) -> list[Hit]:
        hits = await self.search(query, k=k, kinds={"memory"}, graph_expand=False)
        return [h for h in hits if h.score >= min_score]

    def memories(self) -> list[Chunk]:
        return [c for c in self.chunks.values() if c.kind == "memory"]
