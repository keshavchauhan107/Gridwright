"""Persistence of the knowledge base: chunks with embeddings, the knowledge graph, long-term memory, documents.

``PostgresKnowledgeRepository`` is the system of record when a database is configured (tables ``kb_chunk``,
``kb_node``, ``kb_edge``, ``memory_item``, ``kb_document``). ``FileKnowledgeRepository`` keeps only the
long-term memories in a JSON file for database-less development.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridwright.core.logging import get_logger
from gridwright.db.dialect import insert_for
from gridwright.knowledge.corpus import Chunk

log = get_logger(__name__)
BATCH = 500


@dataclass(frozen=True)
class StoredVector:
    content_hash: str
    embedder: str
    vector: list[float]


@dataclass(frozen=True)
class GraphNode:
    id: str
    kind: str
    label: str | None = None
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GraphEdge:
    src: str
    dst: str
    relation: str
    properties: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Memory:
    chunk: Chunk
    vector: StoredVector | None = None


class KnowledgeRepository(Protocol):
    async def load_vectors(self) -> dict[str, StoredVector]: ...

    async def save_corpus(
        self,
        chunks: list[Chunk],
        vectors: dict[str, StoredVector],
        nodes: list[GraphNode],
        edges: list[GraphEdge],
    ) -> None: ...

    async def load_memories(self) -> list[Memory]: ...

    async def add_memory(self, memory: Memory) -> None: ...

    async def get_document(self, key: str) -> dict[str, Any] | None: ...

    async def put_document(self, key: str, content: dict[str, Any]) -> None: ...


class FileKnowledgeRepository:
    """Development fallback: memories in a JSON file, nothing else persisted."""

    def __init__(self, memory_path: Path | None) -> None:
        self.memory_path = memory_path
        self._memories: list[Chunk] | None = None

    async def load_vectors(self) -> dict[str, StoredVector]:
        return {}

    async def save_corpus(
        self,
        chunks: list[Chunk],
        vectors: dict[str, StoredVector],
        nodes: list[GraphNode],
        edges: list[GraphEdge],
    ) -> None:
        return None

    def _read(self) -> list[Chunk]:
        if self._memories is None:
            self._memories = []
            if self.memory_path is not None and self.memory_path.is_file():
                try:
                    raw = json.loads(self.memory_path.read_text(encoding="utf-8"))
                    self._memories = [Chunk.model_validate(item) for item in raw]
                except (OSError, ValueError):
                    log.warning("long-term memory file unreadable", path=str(self.memory_path))
        return self._memories

    async def load_memories(self) -> list[Memory]:
        return [Memory(c) for c in self._read()]

    async def add_memory(self, memory: Memory) -> None:
        memories = self._read()
        memories.append(memory.chunk)
        path = self.memory_path
        if path is None:
            return
        data = json.dumps([c.model_dump(mode="json") for c in memories], ensure_ascii=False, indent=1)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data, encoding="utf-8")

        await asyncio.to_thread(write)

    async def get_document(self, key: str) -> dict[str, Any] | None:
        return None

    async def put_document(self, key: str, content: dict[str, Any]) -> None:
        return None


class PostgresKnowledgeRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def load_vectors(self) -> dict[str, StoredVector]:
        from gridwright.db.models import KbChunkRow

        async with self.sessions() as session:
            rows = (
                await session.execute(
                    select(KbChunkRow.id, KbChunkRow.content_hash, KbChunkRow.embedder, KbChunkRow.embedding)
                )
            ).all()
        return {r.id: StoredVector(r.content_hash, r.embedder, list(r.embedding)) for r in rows}

    async def save_corpus(
        self,
        chunks: list[Chunk],
        vectors: dict[str, StoredVector],
        nodes: list[GraphNode],
        edges: list[GraphEdge],
    ) -> None:
        from gridwright.db.models import KbChunkRow, KbEdgeRow, KbNodeRow
        from gridwright.db.session import transaction

        now = dt.datetime.now(dt.UTC)
        chunk_rows = [
            {
                "id": c.id,
                "kind": c.kind,
                "title": c.title,
                "text": c.text,
                "refs": list(c.refs),
                "metadata_": c.metadata,  # ORM attribute of the "metadata" column
                "content_hash": vectors[c.id].content_hash,
                "embedder": vectors[c.id].embedder,
                "embedding": vectors[c.id].vector,
                "updated_at": now,
            }
            for c in chunks
            if c.kind != "memory" and c.id in vectors
        ]
        node_rows = [
            {"id": n.id, "kind": n.kind, "label": n.label, "properties": n.properties} for n in nodes
        ]
        edge_rows = list(
            {
                (e.src, e.dst, e.relation): {
                    "src": e.src,
                    "dst": e.dst,
                    "relation": e.relation,
                    "properties": e.properties,
                }
                for e in edges
            }.values()
        )
        async with transaction(self.sessions) as session:
            for model in (KbEdgeRow, KbNodeRow, KbChunkRow):
                await session.execute(delete(model))
            for model, rows in ((KbChunkRow, chunk_rows), (KbNodeRow, node_rows), (KbEdgeRow, edge_rows)):
                for start in range(0, len(rows), BATCH):
                    await session.execute(insert(model), rows[start : start + BATCH])
        log.info("knowledge persisted", chunks=len(chunk_rows), nodes=len(node_rows), edges=len(edge_rows))

    async def load_memories(self) -> list[Memory]:
        from gridwright.db.models import MemoryItemRow

        async with self.sessions() as session:
            rows = (await session.scalars(select(MemoryItemRow).order_by(MemoryItemRow.created_at))).all()
        return [
            Memory(
                Chunk(
                    id=r.id,
                    kind="memory",
                    title=f"{r.scope} memory",
                    text=r.text,
                    refs=[f"feeder:{r.feeder_code}"] if r.feeder_code else [],
                    metadata={
                        "scope": r.scope,
                        "thread_id": r.thread_id,
                        "feeder": r.feeder_code,
                        "at": r.created_at.isoformat() if r.created_at else None,
                    },
                ),
                StoredVector("", r.embedder, list(r.embedding)),
            )
            for r in rows
        ]

    async def add_memory(self, memory: Memory) -> None:
        from gridwright.db.models import MemoryItemRow
        from gridwright.db.session import transaction

        c, meta = memory.chunk, memory.chunk.metadata
        async with transaction(self.sessions) as session:
            session.add(
                MemoryItemRow(
                    id=c.id,
                    scope=meta.get("scope", "user"),
                    thread_id=meta.get("thread_id"),
                    feeder_code=meta.get("feeder"),
                    text=c.text,
                    embedder=memory.vector.embedder if memory.vector else "",
                    embedding=memory.vector.vector if memory.vector else [],
                )
            )

    async def get_document(self, key: str) -> dict[str, Any] | None:
        from gridwright.db.models import KbDocumentRow

        async with self.sessions() as session:
            row = await session.get(KbDocumentRow, key)
        return dict(row.content) if row is not None else None

    async def put_document(self, key: str, content: dict[str, Any]) -> None:
        from gridwright.db.models import KbDocumentRow
        from gridwright.db.session import transaction

        async with transaction(self.sessions) as session:
            stmt = insert_for(session, KbDocumentRow).values(key=key, content=content)
            await session.execute(
                stmt.on_conflict_do_update(
                    index_elements=["key"],
                    set_={"content": stmt.excluded.content, "updated_at": dt.datetime.now(dt.UTC)},
                )
            )
