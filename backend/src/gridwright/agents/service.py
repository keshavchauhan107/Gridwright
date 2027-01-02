"""Chat service: one LangGraph run per user turn, streamed to the client as events.

Graph::

    prepare ──▶ route ──▶ llm_agent (supervisor + specialists) ──┐
                     └──▶ rule_agent (deterministic planner) ────┴──▶ finalize

* ``prepare`` loads the thread, appends the user message (with its photos) and assembles the context
  (rolling summary, working entities, the user's screen, recalled long-term memories).
* ``llm_agent`` falls back to ``rule_agent`` when the LLM is unavailable (no key, all keys rate-limited).
* ``finalize`` stores the assistant message with its tool steps and UI actions, then summarises old
  history when the thread grows (context window management).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from gridwright.agents.attachments import Attachment, AttachmentStore, FileAttachmentStore, data_url
from gridwright.agents.followups import suggest
from gridwright.agents.genui import split_fenced
from gridwright.agents.narrate import run_step
from gridwright.agents.prompts import SUMMARISE
from gridwright.agents.rules_planner import RulePlanner
from gridwright.agents.runtime import AgentRunner
from gridwright.agents.scope import DEFAULT_DOMAIN, check_scope, refusal, scope_rule
from gridwright.agents.threads import ChatMessage, Thread, ThreadStore
from gridwright.agents.tools import ToolContext, execute
from gridwright.core.errors import DependencyUnavailableError, NotFoundError
from gridwright.core.logging import get_logger
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.llm.gateway import PREFERRED_MODEL, TURN_MODELS, LLMClient, Message
from gridwright.llm.trace import MAX_QUESTION, TURN, Turn
from gridwright.services.container import Services
from gridwright.services.gridwright_relay_client import relay_summary
from gridwright.voice.context import parse_context

log = get_logger(__name__)
# The composer's "Built-in planner" choice: the rule planner answers at once, no AI model is asked.
BUILTIN_PLANNER = "builtin::planner"
BUILTIN_PLANNER_OPTION = {
    "id": BUILTIN_PLANNER,
    "provider": "builtin",
    "provider_label": "Built-in",
    "model": "planner",
}
HISTORY_TURNS = 12
SUMMARISE_AFTER = 16
KEEP_RECENT = 6
PHOTOS_NEED_LLM = (
    "I can't read photos with the built-in planner; the AI model is needed for that. "
    "Please describe what the photo shows."
)


class TurnState(TypedDict, total=False):
    thread_id: str
    text: str
    attachments: list[Attachment]
    images: list[str]  # data URLs of this turn's photos, sent to the vision model
    ctx: ToolContext
    context: str
    reply: dict[str, Any]
    started: float  # time.monotonic() when the turn began
    fallback: str  # why the built-in planner answered instead of an AI model


class ChatService:
    def __init__(
        self,
        services: Services,
        geo: GeoService,
        knowledge: KnowledgeService,
        threads: ThreadStore,
        llm: LLMClient | None = None,
        attachments: AttachmentStore | None = None,
    ) -> None:
        self.services = services
        self.geo = geo
        self.knowledge = knowledge
        self.threads = threads
        self.attachments = attachments or FileAttachmentStore(None)
        self.llm = llm
        self.runner = AgentRunner(llm, services.settings.llm_max_agent_steps) if llm else None
        self.planner = RulePlanner()
        self.graph = self._build_graph()
        self._background: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ graph
    def _build_graph(self) -> Any:
        g: StateGraph = StateGraph(TurnState)
        g.add_node("prepare", self._prepare)
        g.add_node("llm_agent", self._llm_agent)
        g.add_node("rule_agent", self._rule_agent)
        g.add_node("finalize", self._finalize)
        g.add_edge(START, "prepare")
        g.add_conditional_edges("prepare", self._route, {"llm": "llm_agent", "rules": "rule_agent"})
        g.add_conditional_edges(
            "llm_agent",
            lambda s: "finalize" if s.get("reply") else "rule_agent",
            {"finalize": "finalize", "rule_agent": "rule_agent"},
        )
        g.add_edge("rule_agent", "finalize")
        g.add_edge("finalize", END)
        return g.compile()

    def _route(self, state: TurnState) -> str:
        text = state.get("text", "").strip()
        # slash commands and greetings need no model: answered at once by the built-in planner
        if text.startswith("/") or re.fullmatch(
            r"(hi|hello|hey|help|namaste|what can you do\??)[!. ]*", text.lower()
        ):
            return "rules"
        if self.runner is None or PREFERRED_MODEL.get() == BUILTIN_PLANNER:
            return "rules"
        return "llm"

    async def _prepare(self, state: TurnState) -> TurnState:
        ctx = state["ctx"]
        thread = ctx.thread
        attachments = state.get("attachments", [])
        thread.messages.append(ChatMessage(role="user", content=state["text"], attachments=attachments))
        if thread.title == "New chat":
            thread.title = state["text"][:60] or (attachments[0].name[:60] if attachments else "New chat")
        parts = []
        if thread.summary:
            parts.append(f"Conversation so far:\n{thread.summary}")
        entities = {k: v for k, v in thread.entities.items() if k != "last_route"}
        if entities:
            parts.append(f"Working context: {json.dumps(entities)}")
        if ctx.screen:  # what the user is looking at now: "this feeder", "it", "the selected breaker"
            parts.append(ctx.screen)
        try:
            memories = await self.knowledge.recall(state["text"])
        except Exception:
            memories = []
        if memories:
            parts.append("Relevant long-term memories:\n" + "\n".join(f"- {m.text}" for m in memories))
        await ctx.emit({"type": "status", "text": "Looking at the photo" if attachments else "Thinking"})
        images = [data_url(*await self.attachments.get(a.id)) for a in attachments]
        return {"context": "\n\n" + "\n\n".join(parts) if parts else "", "images": images}

    def _history(self, thread: Thread, images: list[str] | None = None) -> list[Message]:
        """Recent messages for the LLM. Only the latest turn carries its photos; older ones are named."""
        recent = thread.messages[thread.summarised_until :][-HISTORY_TURNS:]
        history: list[Message] = []
        for m in recent:
            text = m.content
            if m.attachments and (m is not recent[-1] or not images):
                text = f"{text}\n[Photos: {', '.join(a.name for a in m.attachments)}]".strip()
            history.append({"role": m.role, "content": text})
        if images and recent:
            history[-1]["content"] = [
                {"type": "text", "text": recent[-1].content or "Here is a photo."},
                *({"type": "image_url", "image_url": {"url": url}} for url in images),
            ]
        return history

    async def _llm_agent(self, state: TurnState) -> TurnState:
        ctx = state["ctx"]
        assert self.runner is not None
        settings = self.services.settings
        context = state.get("context", "")
        try:
            history = self._history(ctx.thread, state.get("images"))
            if settings.scope_guard != "off":
                context = scope_rule(settings.scope_domain or DEFAULT_DOMAIN, settings.scope_label) + context
            if settings.scope_guard == "classifier" and self.llm is not None:
                decision = await check_scope(self.llm, history, settings.scope_domain or DEFAULT_DOMAIN)
                if not decision.in_scope:
                    return {"reply": await self._out_of_scope(ctx, decision.reason)}
            result = await self.runner.supervise(ctx, history, context)
        except DependencyUnavailableError as exc:
            log.warning("llm unavailable, using rule planner", error=exc.message)
            await ctx.emit({"type": "status", "text": "AI model unavailable; using the built-in planner"})
            return {"fallback": why_no_llm(exc.message)}
        text, programs = split_fenced(result.content)
        return {
            "reply": {
                "text": text or "Done.",
                "steps": result.steps,
                "agent": "supervisor",
                "suggestions": [],
                "ui": programs,
            }
        }

    async def _out_of_scope(self, ctx: ToolContext, reason: str) -> dict[str, Any]:
        """The fixed refusal, with a step saying why the question was declined (shown like any other step)."""
        step = {
            "agent": "supervisor",
            "tool": "scope_check",
            "args": {},
            "status": "done",
            "title": "Checked the question against the assistant's scope",
            "summary": f"Outside the scope: {reason}" if reason else "Outside the scope",
            "details": [],
        }
        await ctx.emit({"type": "tool", **step})
        log.info("question out of scope", thread=ctx.thread.id, reason=reason)
        return {
            "text": refusal(self.services.settings.scope_label),
            "steps": [step],
            "agent": "supervisor",
            "suggestions": [],
            "ui": [],
        }

    async def _rule_agent(self, state: TurnState) -> TurnState:
        planned = await self.planner.reply(state["ctx"], state["text"])
        text = planned.text
        if state.get("images"):
            text = f"{PHOTOS_NEED_LLM}\n\n{text}" if state["text"] else PHOTOS_NEED_LLM
        return {
            "reply": {
                "text": text,
                "steps": planned.steps,
                "agent": "planner",
                "suggestions": planned.suggestions,
            }
        }

    async def _finalize(self, state: TurnState) -> TurnState:
        ctx, reply = state["ctx"], state["reply"]
        tool_ui = ctx.ui.program()
        duration_ms = round((time.monotonic() - state.get("started", time.monotonic())) * 1000)
        models = TURN_MODELS.get() or []
        answered_by = models[-1] if models and reply.get("agent") != "planner" else "planner"
        message = ChatMessage(
            role="assistant",
            content=reply["text"],
            duration_ms=duration_ms,
            model=answered_by,
            fallback=state.get("fallback") if answered_by == "planner" else None,
            steps=reply.get("steps", []),
            actions=ctx.actions,
            suggestions=reply.get("suggestions")
            or suggest(
                state.get("text", ""),
                reply.get("steps", []),
                ctx.thread.entities.get("active_feeder"),
                ctx.thread.entities.get("last_study"),
            ),
            agent=reply.get("agent"),
            ui=([tool_ui] if tool_ui else []) + reply.get("ui", []),
        )
        log.info(
            "chat turn",
            thread=ctx.thread.id,
            ms=duration_ms,
            route="rules" if answered_by == "planner" else "llm",
            model=answered_by,
            llm_calls=len(models),
            steps=len(message.steps),
            fallback=message.fallback,
        )
        ctx.thread.messages.append(message)
        await self._maybe_summarise(ctx.thread)
        await self.threads.save(ctx.thread)
        if ctx.changed_feeders:
            task = asyncio.create_task(self._refresh_knowledge())
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        await ctx.emit({"type": "message", "message": message.model_dump(mode="json")})
        return {}

    async def _refresh_knowledge(self) -> None:
        try:
            await self.knowledge.build()
        except Exception:
            log.exception("knowledge refresh failed")

    async def _maybe_summarise(self, thread: Thread) -> None:
        pending = len(thread.messages) - thread.summarised_until
        if pending <= SUMMARISE_AFTER:
            return
        cut = len(thread.messages) - KEEP_RECENT
        old = thread.messages[thread.summarised_until : cut]
        transcript = "\n".join(f"{m.role}: {m.content[:500]}" for m in old)
        summary = ""
        settings = self.services.settings
        if settings.relay_url and PREFERRED_MODEL.get() != BUILTIN_PLANNER:
            # Relay owns retries. Use the extractive summary below if it is unavailable.
            with suppress(DependencyUnavailableError):
                summary = await relay_summary(settings, SUMMARISE, transcript)
        elif self.llm is not None and PREFERRED_MODEL.get() != BUILTIN_PLANNER:
            try:
                response = await self.llm.chat(
                    [{"role": "system", "content": SUMMARISE}, {"role": "user", "content": transcript}],
                    role="fast",
                )
                summary = response.content.strip()
            except DependencyUnavailableError:
                summary = ""
        if not summary:  # extractive fallback
            summary = "\n".join(f"- {m.role}: {m.content.splitlines()[0][:160]}" for m in old if m.content)
        thread.summary = (thread.summary + "\n" + summary).strip()[-6000:]
        thread.summarised_until = cut

    # ------------------------------------------------------------------ public API
    async def stream(
        self,
        thread_id: str | None,
        text: str,
        context: dict[str, Any] | None = None,
        attachment_ids: list[str] | None = None,
        model: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Start a turn and return its event stream (``model``: the user's pick, ``None`` = automatic).

        The thread and the photos are resolved before the first event, so an unknown thread or attachment
        fails the request (404) instead of the stream.
        """
        thread = await self.threads.get(thread_id) if thread_id else await self.threads.create()
        try:
            attachments = await self.attachments.link(attachment_ids or [], thread.id)
        except NotFoundError:
            if not thread_id:
                await self.threads.delete(thread.id)
            raise
        return self._run_turn(thread, text, attachments, context, model)

    async def _run_turn(
        self,
        thread: Thread,
        text: str,
        attachments: list[Attachment],
        context: dict[str, Any] | None,
        model: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        screen = parse_context(context) if context else None
        if screen and screen.active_feeder:
            thread.entities["active_feeder"] = screen.active_feeder  # what the user is looking at wins
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        async def emit(event: dict[str, Any]) -> None:
            await queue.put(event)

        ctx = ToolContext(
            services=self.services,
            geo=self.geo,
            knowledge=self.knowledge,
            thread=thread,
            emit=emit,
            screen=screen.summary() if screen else "",  # transient: this turn only
        )
        await emit({"type": "thread", "thread": thread.brief()})

        async def run() -> None:
            PREFERRED_MODEL.set(model or None)  # this turn's task only
            TURN_MODELS.set([])
            TURN.set(Turn(uuid.uuid4().hex[:12], thread.id, text.strip()[:MAX_QUESTION] or "(photo)"))
            try:
                await self.graph.ainvoke(
                    {
                        "thread_id": thread.id,
                        "text": text,
                        "attachments": attachments,
                        "ctx": ctx,
                        "started": time.monotonic(),
                    }
                )
            except Exception as exc:
                log.exception("chat turn failed", thread=thread.id)
                await queue.put({"type": "error", "message": f"Something went wrong: {exc}"})
            finally:
                await queue.put({"type": "done", "thread_id": thread.id})
                await queue.put(None)

        task = asyncio.create_task(run())
        try:
            while (event := await queue.get()) is not None:
                yield event
        finally:
            if not task.done():
                task.cancel()

    async def send(
        self,
        thread_id: str | None,
        text: str,
        context: dict[str, Any] | None = None,
        attachment_ids: list[str] | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """Non-streaming helper: run a turn and return the final assistant message and all events."""
        events = [e async for e in await self.stream(thread_id, text, context, attachment_ids, model)]
        message = next((e["message"] for e in reversed(events) if e["type"] == "message"), None)
        thread_id = next((e["thread_id"] for e in events if e["type"] == "done"), thread_id)
        return {"thread_id": thread_id, "message": message, "events": events}

    async def decide(self, thread_id: str, action_id: str, approve: bool) -> dict[str, Any]:
        thread = await self.threads.get(thread_id)
        action = next((a for a in thread.pending if a.id == action_id), None)
        if action is None:
            raise NotFoundError(f"No pending action {action_id!r}")
        thread.pending = [a for a in thread.pending if a.id != action_id]
        events: list[dict[str, Any]] = []

        async def emit(event: dict[str, Any]) -> None:
            events.append(event)

        if approve:
            ctx = ToolContext(
                services=self.services,
                geo=self.geo,
                knowledge=self.knowledge,
                thread=thread,
                emit=emit,
                approved=True,
            )
            result, step = await run_step(
                ctx, "supervisor", action.tool, action.arguments,
                lambda: execute(ctx, action.tool, action.arguments),
            )  # fmt: skip
            text = (
                f"Done: {action.description}."
                if "error" not in result
                else f"The action failed: {result['error']}"
            )
            if action.tool == "apply_study_recommendation" and "error" not in result:
                from gridwright.agents.rules_planner import _applied_answer

                text = _applied_answer(result)
            tool_ui = ctx.ui.program()
            message = ChatMessage(
                role="assistant",
                content=text,
                actions=ctx.actions,
                ui=[tool_ui] if tool_ui else [],
                steps=[step],
            )
        else:
            message = ChatMessage(role="assistant", content=f"Cancelled: {action.description}.")
        thread.messages.append(message)
        await self.threads.save(thread)
        return {"thread_id": thread.id, "message": message.model_dump(mode="json"), "events": events}


_REASONS: list[tuple[str, str]] = [
    (r"unreachable|ConnectError|connection attempts failed|ConnectTimeout", "not reachable"),
    (r"rate limited|429", "rate-limited"),
    (r"402|credits|Payment Required", "out of credit"),
    (r"401|403|invalid api key|unauthori[sz]ed", "key rejected"),
    (r"no attempt made", "skipped"),
    (r"timed? ?out|Timeout", "timed out"),
]
_NAMES = {
    "local": "Local server",
    "gemini": "Gemini",
    "openrouter": "OpenRouter",
    "huggingface": "Hugging Face",
}


def why_no_llm(message: str) -> str:
    """The gateway's error as one short line per provider, e.g. 'Gemini rate-limited · OpenRouter out of credit'."""
    seen: dict[str, str] = {}
    for part in message.removeprefix("All LLM providers failed: ").split(" | "):
        name = part.split(":", 1)[0].split(" ")[0].strip()
        if name not in _NAMES or (name in seen and seen[name] != "skipped"):
            continue
        reason = next((label for pattern, label in _REASONS if re.search(pattern, part, re.I)), "failed")
        if name not in seen or reason != "skipped":
            seen[name] = reason
    return " · ".join(f"{_NAMES[n]} {r}" for n, r in seen.items()) or "no AI model configured"
