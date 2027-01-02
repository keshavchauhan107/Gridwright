"""MCP server: the service's operations as tools (``gridwright-study mcp``)."""

from __future__ import annotations

import asyncio
from typing import Any

from mcp.server.mcpserver import MCPServer

from gridwright_study.catalogue import catalogue as get_catalogue
from gridwright_study.config import Settings, get_settings
from gridwright_study.digest import digest
from gridwright_study.errors import InvalidRequest, StudyError
from gridwright_study.jobs import Jobs
from gridwright_study.platform import fetch_feeder
from gridwright_study.results import ResultStore

INSTRUCTIONS = (
    "Gridwright Study runs OpenDSS studies on distribution feeders. "
    "Give either network+equipment (network.schema.json) "
    "or feeder+gridwright_url. run_study for powerflow / load_growth; what_if with a scenario (edits such as "
    "scale_load, add_der, add_capacitor, set_switch, disable_element) to compare with the base case. Places must "
    "be given as lonlat; the service does not geocode. Call catalogue for the vocabulary."
)


def build_mcp_server(settings: Settings | None = None) -> MCPServer:
    settings = settings or get_settings()
    store = ResultStore(settings.results_dir)
    jobs = Jobs(store, 1, inline=True)
    server = MCPServer(name="gridwright_study", title="Gridwright Study", instructions=INSTRUCTIONS)

    def _inputs(
        network: dict | None,
        equipment: list | None,
        feeder: str | None,
        gridwright_url: str | None,
        scenario: dict | None = None,
    ) -> tuple[dict, list]:
        if network:
            return network, equipment or []
        if feeder and gridwright_url:
            return fetch_feeder(gridwright_url, feeder, scenario=scenario)
        raise InvalidRequest("Give network (+ equipment), or feeder and gridwright_url")

    async def _run(body: dict[str, Any], wait_seconds: float) -> dict[str, Any]:
        try:
            study_id, _ = jobs.submit(body)
            await jobs.wait(study_id, wait_seconds)
            return digest(store.result(study_id))
        except StudyError as exc:
            return exc.to_dict()

    @server.tool(description="Run one study (powerflow, load_growth) on a feeder. Returns a digest with study_id.")
    async def run_study(
        study_type: str,
        network: dict | None = None,
        equipment: list | None = None,
        feeder: str | None = None,
        gridwright_url: str | None = None,
        options: dict | None = None,
        limits: dict | None = None,
        wait_seconds: float = 120,
    ) -> dict[str, Any]:
        try:
            net, eq = await asyncio.to_thread(_inputs, network, equipment, feeder, gridwright_url)
        except StudyError as exc:
            return exc.to_dict()
        body = {
            "network": net,
            "equipment": eq,
            "study_type": study_type,
            "options": options or {},
            "limits": limits or {},
        }
        return await _run(body, wait_seconds)

    @server.tool(
        description="Apply a scenario (what-if edits) in memory, run the studies and compare with the base "
        "case. scenario = {name, edits:[{op, ...}], load_levels?, sweep?: {edit, field, values}}. compare_with: "
        "a stored study_id of the same feeder, to compare with that study as well."
    )
    async def what_if(
        scenario: dict,
        studies: list[str] | None = None,
        network: dict | None = None,
        equipment: list | None = None,
        feeder: str | None = None,
        gridwright_url: str | None = None,
        limits: dict | None = None,
        compare_with: str = "base",
        wait_seconds: float = 120,
    ) -> dict[str, Any]:
        try:
            net, eq = await asyncio.to_thread(_inputs, network, equipment, feeder, gridwright_url, scenario)
        except StudyError as exc:
            return exc.to_dict()
        body = {
            "network": net,
            "equipment": eq,
            "scenario": scenario,
            "compare_with": compare_with,
            "studies": studies or ["powerflow"],
            "limits": limits or {},
        }
        return await _run(body, wait_seconds)

    @server.tool(
        description="Run an earlier study again with the same options, scenario and limits, as a new study: on the "
        "network given (network+equipment, or feeder+gridwright_url), or on the network it had. The earlier "
        "study is kept."
    )
    async def rerun_study(
        study_id: str,
        network: dict | None = None,
        equipment: list | None = None,
        feeder: str | None = None,
        gridwright_url: str | None = None,
        wait_seconds: float = 120,
    ) -> dict[str, Any]:
        try:
            inputs: dict[str, Any] = {}
            if network or feeder:
                net, eq = await asyncio.to_thread(_inputs, network, equipment, feeder, gridwright_url)
                inputs = {"network": net, "equipment": eq}
            new_id = jobs.rerun(study_id, inputs)
            await jobs.wait(new_id, wait_seconds)
            return digest(store.result(new_id))
        except StudyError as exc:
            return exc.to_dict()

    @server.tool(description="Status of a study (queued, running, done, failed).")
    async def study_status(study_id: str) -> dict[str, Any]:
        try:
            return store.status(study_id)
        except StudyError as exc:
            return exc.to_dict()

    @server.tool(description="A study's result: a digest by default, the full result with full=true.")
    async def get_study(study_id: str, full: bool = False) -> dict[str, Any]:
        try:
            res = store.result(study_id)
        except StudyError as exc:
            return exc.to_dict()
        return res if full else digest(res)

    @server.tool(description="Recent studies, newest first, optionally for one feeder or study type.")
    async def list_studies(feeder: str | None = None, study_type: str | None = None, limit: int = 20) -> dict:
        return {"studies": store.list(feeder, study_type, limit)}

    @server.tool(description="Side-by-side summary of several studies.")
    async def compare_studies(study_ids: list[str]) -> dict[str, Any]:
        rows = []
        for sid in study_ids:
            try:
                d = digest(store.result(sid))
            except StudyError as exc:
                d = exc.to_dict() | {"study_id": sid}
            rows.append(d)
        return {"studies": rows}

    @server.tool(description="One map overlay of a study (values keyed by platform element ids, legend, markers).")
    async def get_overlay(study_id: str, name: str, level: float | None = None) -> dict[str, Any]:
        try:
            ov = store.overlay(study_id, name, level)
        except StudyError as exc:
            return exc.to_dict()
        ov = dict(ov)
        ov["values"] = ov["values"][:200]
        return ov

    @server.tool(
        description="Rows of a study's results table. kind: sections, transformers, nodes, loads, devices or laterals. "
        "sort: a column (loading_pct, losses_kw, pf, v_min_pu, drop_pct, spare_kva, ...); case: base, scenario or "
        "change; at_least / at_most limit the sort column; where: {column: value}; ids: named elements."
    )
    async def get_elements(
        study_id: str,
        kind: str = "sections",
        sort: str | None = None,
        order: str | None = None,
        top: int = 10,
        case: str | None = None,
        level: float | None = None,
        ids: list[str] | None = None,
        where: dict | None = None,
        at_least: float | None = None,
        at_most: float | None = None,
    ) -> dict[str, Any]:
        try:
            return store.elements(
                study_id,
                kind,
                level,
                case=case,
                sort=sort,
                order=order,
                top=top,
                ids=ids,
                where=where,
                at_least=at_least,
                at_most=at_most,
            )
        except StudyError as exc:
            return exc.to_dict()

    @server.tool(description="The vocabulary: study types (implemented or planned), scenario ops, overlays, rules.")
    async def catalogue() -> dict[str, Any]:
        return get_catalogue()

    return server
