"""Agent runtime: tool-calling loops for the supervisor and its specialist sub-agents (deep-agent pattern)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import Field

from gridwright.agents.narrate import run_step
from gridwright.agents.prompts import SPECIALISTS, SUPERVISOR, SUPERVISOR_TOOLS
from gridwright.agents.tools import TOOLS, ToolContext, _Args, compact, execute
from gridwright.llm.gateway import LLMClient, Message, ToolCall


@dataclass
class LoopResult:
    content: str
    steps: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: int = 0


class DelegateArgs(_Args):
    agent: str = Field(description="One of: hierarchy, designer, validator, analyst")
    task: str = Field(description="Self-contained task description with all names, numbers and constraints")


def tool_schemas(names: list[str], extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    return [TOOLS[n].schema() for n in names if n in TOOLS] + (extra or [])


DELEGATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "delegate",
        "description": "Hand a step to a specialist agent and get its report back.",
        "parameters": {k: v for k, v in DelegateArgs.model_json_schema().items() if k != "title"},
    },
}


class AgentRunner:
    def __init__(self, llm: LLMClient, max_steps: int = 12) -> None:
        self.llm = llm
        self.max_steps = max_steps

    async def loop(
        self,
        ctx: ToolContext,
        agent: str,
        system: str,
        messages: list[Message],
        tool_names: list[str],
        *,
        allow_delegate: bool = False,
        depth: int = 0,
    ) -> LoopResult:
        schemas = tool_schemas(tool_names, [DELEGATE_SCHEMA] if allow_delegate else None)
        transcript: list[Message] = [{"role": "system", "content": system}, *messages]
        result = LoopResult(content="")
        who = "" if agent == "supervisor" else f"{agent.capitalize()} specialist: "
        for turn in range(self.max_steps):
            if turn:
                await ctx.emit({"type": "status", "text": f"{who}deciding the next step"})
            elif who:
                await ctx.emit({"type": "status", "text": f"{who}working on it"})
            response = await self.llm.chat(transcript, tools=schemas, role="planner")
            transcript.append(response.as_message())
            # What the model thought before acting: its words before the tool calls and any reasoning the provider
            # returned. Kept as a "Thinking" step so the chat shows why each tool was called, as Claude does.
            said = response.content.strip() if response.tool_calls else ""
            if said or response.reasoning.strip():
                result.steps.append(await _thinking_step(ctx, agent, said, response.reasoning))
            if not response.tool_calls:
                result.content = response.content.strip()
                return result
            if said:
                await ctx.emit({"type": "status", "text": who + said[:200]})
            for call in response.tool_calls:
                result.tool_calls += 1

                async def run(call: ToolCall = call) -> dict[str, Any]:
                    if call.name == "delegate" and allow_delegate:
                        return await self._delegate(ctx, call.arguments, depth)
                    if call.name in tool_names:
                        return await execute(ctx, call.name, call.arguments)
                    return {"error": f"Tool {call.name!r} is not available to the {agent} agent"}

                output, step = await run_step(ctx, agent, call.name, call.arguments, run)
                if sub_steps := output.pop(
                    "_steps", None
                ):  # the specialist's own steps, shown nested in the chat
                    step["steps"] = sub_steps
                result.steps.append(step)
                transcript.append({"role": "tool", "tool_call_id": call.id, "content": compact(output)})
        result.content = "I stopped after the maximum number of steps; here is what was done so far."
        return result

    async def _delegate(self, ctx: ToolContext, arguments: dict[str, Any], depth: int) -> dict[str, Any]:
        try:
            args = DelegateArgs.model_validate(arguments)
        except Exception as exc:
            return {"error": f"Invalid delegate arguments: {exc}"}
        if args.agent not in SPECIALISTS:
            return {"error": f"Unknown agent {args.agent!r}", "agents": sorted(SPECIALISTS)}
        if depth > 0:
            return {"error": "Specialists cannot delegate further"}
        system, tools = SPECIALISTS[args.agent]
        context = _entity_context(ctx)
        sub = await self.loop(
            ctx,
            args.agent,
            system + context,
            [{"role": "user", "content": args.task}],
            tools,
            depth=depth + 1,
        )
        return {
            "agent": args.agent,
            "report": sub.content,
            "tool_calls": sub.tool_calls,
            "steps": [
                {"tool": s["tool"], "status": s["status"], "summary": s["summary"]}
                for s in sub.steps
                if s["tool"] != THINKING  # the supervisor gets the specialist's report, not its reasoning
            ],
            "_steps": sub.steps,  # full steps for the stored delegation step; removed before the model sees it
        }

    async def supervise(self, ctx: ToolContext, messages: list[Message], context: str) -> LoopResult:
        return await self.loop(
            ctx, "supervisor", SUPERVISOR + context, messages, SUPERVISOR_TOOLS, allow_delegate=True
        )


THINKING = "thinking"  # step "tool" name of the model's reasoning (no tool runs)


async def _thinking_step(ctx: ToolContext, agent: str, said: str, reasoning: str) -> dict[str, Any]:
    """A finished step holding what the model said before acting and its reasoning, emitted to the live chat."""
    said_lines = [line.strip() for line in said.splitlines() if line.strip()]
    reasoning_lines = [line.strip() for line in reasoning.splitlines() if line.strip()]
    title = (said_lines or reasoning_lines or ["Thinking"])[0]
    if len(title) > 160:
        title = title[:160].rsplit(" ", 1)[0] + " …"
    step = {
        "agent": agent,
        "tool": THINKING,
        "args": {},
        "status": "done",
        "title": title,
        "summary": "",
        "details": [*said_lines[1:], *reasoning_lines][:60],
    }
    await ctx.emit({"type": "tool", **step})
    return step


def _entity_context(ctx: ToolContext) -> str:
    entities = {k: v for k, v in ctx.thread.entities.items() if k != "last_route"}
    if "last_route" in ctx.thread.entities:
        entities["last_route_ref"] = ctx.thread.entities["last_route"].get("ref")
    out = f"\n\nWorking context: {json.dumps(entities)}" if entities else ""
    return out + (f"\n\n{ctx.screen}" if ctx.screen else "")
