"""Attach geo services, knowledge, agents and chat to the services container."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI

from gridwright.agents.attachments import AttachmentStore, FileAttachmentStore
from gridwright.agents.service import ChatService
from gridwright.agents.threads import FileThreadStore, ThreadStore
from gridwright.core.logging import get_logger
from gridwright.geo.gazetteer import make_gazetteer
from gridwright.geo.osm import GeoService
from gridwright.knowledge.embedding import Embedder, HashingEmbedder, OpenAICompatibleEmbedder
from gridwright.knowledge.repository import PostgresKnowledgeRepository
from gridwright.knowledge.service import KnowledgeService
from gridwright.llm.gateway import LLMClient, LLMGateway
from gridwright.llm.trace import LlmTracer
from gridwright.llm.usage import UsageService
from gridwright.services.container import Services
from gridwright.services.database import postgres_store
from gridwright.services.web_search import WebSearch
from gridwright.sketch.service import SketchService
from gridwright.sketch.store import FileSketchStore, SketchStore
from gridwright.store.postgres_attachments import PostgresAttachmentStore
from gridwright.store.postgres_sketches import PostgresSketchStore
from gridwright.store.postgres_threads import PostgresThreadStore

log = get_logger(__name__)


def _embedder(services: Services) -> Embedder:
    s = services.settings
    if s.embedding_model and s.openrouter_api_keys:
        return OpenAICompatibleEmbedder(
            s.embedding_base_url or s.openrouter_base_url,
            s.embedding_model,
            s.openrouter_api_keys[0].get_secret_value(),
        )
    return HashingEmbedder()


def attach_extensions(app: FastAPI, services: Services, llm: LLMClient | None = None) -> None:
    settings = services.settings
    geo = GeoService(settings, gazetteer=make_gazetteer(services))
    store = postgres_store(services)
    threads: ThreadStore
    attachments: AttachmentStore
    sketch_store: SketchStore
    if store is not None:  # the database holds chats, memories and the knowledge graph
        knowledge = KnowledgeService(
            services, _embedder(services), repository=PostgresKnowledgeRepository(store.sessions)
        )
        threads = PostgresThreadStore(store.sessions)
        attachments = PostgresAttachmentStore(store.sessions)
        sketch_store = PostgresSketchStore(store.sessions)
    else:
        knowledge = KnowledgeService(
            services, _embedder(services), memory_path=settings.workspace_file.with_name("memories.json")
        )
        threads = FileThreadStore(settings.workspace_file.with_name("threads.json"))
        attachments = FileAttachmentStore(settings.workspace_file.with_name("attachments"))
        sketch_store = FileSketchStore(settings.workspace_file.with_name("sketches"))
    from gridwright.store.postgres_rules import PostgresLlmCallLog

    call_log = PostgresLlmCallLog(store.sessions) if store else None
    tracer = LlmTracer()
    if llm is None and settings.llm_enabled:
        llm = LLMGateway(settings, usage_sink=call_log, tracer=tracer)
    chat = ChatService(services, geo, knowledge, threads, llm, attachments)
    web = WebSearch(settings)
    closers: list[Any] = [geo.close, web.close]
    if isinstance(llm, LLMGateway):
        closers.append(llm.close)
    services.extras.update(
        {
            "geo": geo,
            "web": web,  # the agents' web_search tool
            "knowledge": knowledge,
            "chat": chat,
            "threads": threads,
            "llm": llm,
            "tracer": tracer,  # agents/narrate.py times the tools with it
            "usage": UsageService(
                tracer, call_log.calls if call_log else None, getattr(llm, "key_stats", None)
            ),
            "closers": closers,
            "sketches": SketchService(services, sketch_store),  # vision detector from extras["llm"]
        }
    )

    async def warm() -> None:
        try:
            await services.store.overview()  # first map load then hits the cache
        except Exception:
            log.exception("network overview warm-up failed")
        try:
            await knowledge.build()
        except Exception:
            log.exception("knowledge warm-up failed")
        if isinstance(llm, LLMGateway):  # what each model accepts (audio, video, JSON): read when stale
            await llm.capabilities.refresh_if_stale()  # never raises

    services.extras["warmup"] = asyncio.get_event_loop().create_task(warm())
    log.info("agents ready", llm="openrouter" if llm else "rule-based")
