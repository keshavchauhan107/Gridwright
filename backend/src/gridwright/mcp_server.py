"""MCP server exposing Gridwright's tools to external MCP clients (e.g. Claude Desktop, IDEs).

Run with ``uv run gridwright mcp`` (stdio) or ``uv run gridwright mcp --transport streamable-http``.
Tools that need the user's approval in the Gridwright chat (deletions) are not exposed.
"""

from __future__ import annotations

import inspect
from typing import Any

from mcp.server.mcpserver import MCPServer

from gridwright.agents.threads import Thread
from gridwright.agents.tools import TOOLS, Tool, ToolContext, execute
from gridwright.config import Settings
from gridwright.geo.gazetteer import make_gazetteer
from gridwright.geo.osm import GeoService
from gridwright.knowledge.service import KnowledgeService
from gridwright.services.container import Services, build_services

INSTRUCTIONS = (
    "Gridwright plans medium-voltage distribution networks. Use hierarchy_search to find substations and feeders, "
    "create_feeder to design feeders (geo or schematic), validate_feeder and auto_fix to check them, "
    "run_load_flow for voltage drop and loading. Call load_skill for step-by-step guidance."
)


def _wrap(spec: Tool, ctx: ToolContext) -> Any:
    async def handler(**kwargs: Any) -> dict[str, Any]:
        return await execute(ctx, spec.name, {k: v for k, v in kwargs.items() if v is not None})

    params = []
    annotations: dict[str, Any] = {}
    for name, field in spec.args.model_fields.items():
        default = inspect.Parameter.empty if field.is_required() else field.default
        params.append(
            inspect.Parameter(
                name, inspect.Parameter.KEYWORD_ONLY, default=default, annotation=field.annotation
            )
        )
        annotations[name] = field.annotation
    handler.__signature__ = inspect.Signature(params, return_annotation=dict[str, Any])  # type: ignore[attr-defined]
    handler.__annotations__ = {**annotations, "return": dict[str, Any]}
    handler.__name__ = spec.name
    handler.__doc__ = spec.description
    return handler


def build_mcp_server(services: Services | None = None, settings: Settings | None = None) -> MCPServer:
    services = services or build_services(settings or Settings())
    geo = GeoService(services.settings, gazetteer=make_gazetteer(services))
    knowledge = KnowledgeService(services)

    async def emit(_: dict[str, Any]) -> None:
        return None

    ctx = ToolContext(
        services=services, geo=geo, knowledge=knowledge, thread=Thread(title="MCP session"), emit=emit
    )
    server = MCPServer(name="gridwright", title="Gridwright", instructions=INSTRUCTIONS)
    for spec in TOOLS.values():
        if spec.needs_approval or spec.name == "write_todos":
            continue
        server.add_tool(_wrap(spec, ctx), name=spec.name, description=spec.description)
    return server
