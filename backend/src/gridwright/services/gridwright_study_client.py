"""Client of the Gridwright Study service (``gridwright-study/``, ``gridwright-study serve``): OpenDSS studies and what-if scenarios.

The service has no access to the platform store, so every request carries the feeder's network and the equipment
items it references. Results come back as JSON in the contract of ``gridwright-study/docs/contracts``.
"""

from __future__ import annotations

import asyncio
import difflib
import math
import ssl
import time
from functools import cache
from typing import Any

import httpx

from gridwright.config import Settings
from gridwright.core.errors import DependencyUnavailableError, NotFoundError, ValidationFailedError
from gridwright.core.logging import get_logger
from gridwright.domain.enums import EquipmentType
from gridwright.domain.equipment import EquipmentLibrary
from gridwright.domain.network import FeederNetwork
from gridwright.formats.nahb.codec import referenced_equipment
from gridwright.services.container import Services

log = get_logger(__name__)

DIGEST_KEYS = (
    "min_voltage_pu", "min_voltage_node", "max_voltage_pu", "max_voltage_node", "max_line_loading_pct",
    "max_line_loading_section", "max_transformer_loading_pct", "max_transformer_loading_device",
    "substation_transformer_loading_pct", "losses_kw", "losses_pct", "load_kw", "load_kvar", "load_pf",
    "source_kw", "source_kvar", "source_pf", "reverse_flow_kw",
    "der_kw", "violations", "converged",
    # phase-2 studies
    "devices", "devices_failing_duty", "devices_failing_reach", "ratings_assumed", "ratings_implausible",
    "sections_not_cleared", "max_fault_ka", "head_fault_3ph_ka", "banks", "total_kvar", "losses_before_kw",
    "losses_after_kw", "min_voltage_before_pu", "min_voltage_after_pu", "no_bank_reason", "nodes_tested",
    "min_hosting_kw", "min_hosting_node", "median_hosting_kw", "max_hosting_kw", "max_hosting_node",
    "binding_limits", "not_assessed_reason",
    # phase-3 studies
    "containers", "sites", "container_kw", "container_kwh", "peak_before_kw", "peak_after_kw", "peak_reduction_kw",
    "peak_reduction_pct", "peak_hour_before", "energy_losses_before_kwh", "energy_losses_after_kwh",
    "hours_with_new_violations", "solver", "target_met", "energy_load_kwh", "energy_losses_kwh", "losses_pct_energy",
    "peak_hour", "peak_kw", "load_factor", "annual_losses_mwh_estimate", "contingencies", "ties", "with_unserved_load",
    "restorable", "worst_unserved_kw", "worst_outage",
    # phase-4 studies
    "regulators", "switched_capacitors", "tap_ops_per_day", "capacitor_switchings_per_day", "lowest_voltage_today_pu",
    "cvr_setpoint_today_pu", "cvr_setpoint_pu", "cvr_energy_saving_kwh", "cvr_energy_saving_pct",
    "cvr_peak_reduction_kw", "cvr_lowest_voltage_pu", "cvr_note", "max_vuf_pct", "max_vuf_node", "nodes_over_limit",
    "head_current_a", "head_current_unbalance_pct", "phase_kw", "single_phase_laterals", "moves", "max_vuf_after_pct",
    "head_current_unbalance_after_pct",
    # phase-5 studies
    "assessed", "reason", "max_thd_pct", "max_thd_node", "nodes_over_thd", "nodes_over_individual", "highest_order",
    "capacitors", "resonance_risks", "supply_points", "saifi", "saidi_h", "caidi_h", "ens_kwh", "asai",
    "protective_devices", "saifi_after", "saidi_after_h", "ens_after_kwh",
    # phase-6
    "customers", "basis", "maifi", "maifi_after", "reclosing_devices", "fuse_saving",
    # phase 7 and 10
    "pairs", "miscoordinated", "worst_margin_s", "worst_pair", "slow_clearing", "curves_assumed", "relays_to_regrade",
    "max_dial_suggested", "miscoordinated_after_grading", "max_incident_energy_cal_cm2", "max_location",
    "max_cleared_by", "max_clearing_s", "locations_over_40", "locations_over_8", "mv_max_cal_cm2", "lv_max_cal_cm2",
    "two_second_rule", "not_cleared", "out_of_model_range", "ppe_counts", "motor_node", "motor_kw", "starter",
    "starting_kva", "dip_motor_pct", "dip_motor_limit_pct", "motor_voltage_start_pu", "max_dip_others_pct",
    "max_dip_others_node", "dip_others_limit_pct", "customer_nodes_over_limit", "can_start", "meets_limits",
    "recommended_starter", "recommended_dip_motor_pct", "recommended_dip_others_pct", "starting_capacitor_kvar",
    "acceleration_time_s", "place_distance_m",
    # phase 8
    "energy_load_mwh", "energy_losses_mwh", "peak_when", "hours_undervoltage", "hours_overload", "der_energy_mwh",
    "method", "transformer_max_aging_factor", "holds", "unserved_kwh", "battery_kwh_needed", "battery_kw_needed",
    "island_min_voltage_pu", "grid_forming", "grid_former_loading_pct", "island_peak_load_kw", "boundary",
    "duration_h", "islands",
)  # fmt: skip
BY_FEEDER_KEYS = ("min_voltage_pu", "max_line_loading_pct", "max_transformer_loading_pct", "losses_kw", "load_kw",
                  "violations", "backfed_by")  # fmt: skip


@cache
def _certificates() -> ssl.SSLContext:
    """Loaded once: reading the certificate store takes about a second on Windows and blocks the event loop."""
    return httpx.create_ssl_context()


class GridStudyClient:
    def __init__(self, settings: Settings) -> None:
        if not settings.study_url:
            raise DependencyUnavailableError(
                "The Gridwright Study service is not configured (set GRIDWRIGHT_STUDY_URL, e.g. http://localhost:8095)"
            )
        self.base = settings.study_url.rstrip("/")
        self.sync_wait = settings.study_sync_wait
        headers = {"X-API-Key": settings.study_api_key} if settings.study_api_key else {}
        self.timeout = httpx.Timeout(settings.study_timeout_seconds, connect=3.0)
        self.headers = headers
        # a plain http:// URL needs no TLS, so no certificates are loaded (as in gridwright_voice_client)
        self.verify = False if self.base.startswith("http://") else _certificates()

    async def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout, headers=self.headers, verify=self.verify
            ) as client:
                response = await client.request(method, f"{self.base}{path}", **kwargs)
        except httpx.HTTPError as exc:
            raise DependencyUnavailableError(
                f"The Gridwright Study service is not reachable at {self.base}"
            ) from exc
        if response.status_code == 404:
            raise NotFoundError(response.json().get("message", "Not found"))
        if response.status_code == 422:
            body = response.json()
            raise ValidationFailedError(
                body.get("message", "Invalid study request"), details={"errors": body.get("details")}
            )
        if response.status_code >= 400:
            raise DependencyUnavailableError(
                f"Gridwright Study service error {response.status_code}: {response.text[:300]}"
            )
        return response

    @staticmethod
    async def payload(
        services: Services, feeder_code: str, scenario: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """The network, the equipment it references and what ``scenario`` asks for, in the service's request shape."""
        net = await services.networks.get(feeder_code)
        library = await services.store.library()
        keys = referenced_equipment([net]) | scenario_equipment(library, scenario)
        equipment = [e.model_dump(mode="json", exclude={"raw"}) for e in library.items if e.key in keys]
        body = {"network": net.model_dump(mode="json"), "equipment": equipment}
        return body | await _measured(services, [net])

    @staticmethod
    async def payload_substation(
        services: Services, substation: str, scenario: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """All feeders of a substation (those with a drawn network) and the equipment they reference, as
        ``networks`` + ``substation`` for a study of them together (gridwright-study core/multifeeder.py)."""
        h = await services.hierarchy.get()
        text = substation.strip()
        sub = h.substation(text.upper()) or next(
            (s for s in h.substations if text.lower() in s.name.lower() or text.lower() in s.code.lower()),
            None,
        )
        if sub is None:
            raise NotFoundError(f"No substation matches {substation!r}")
        nets = []
        for f in h.feeders_of(sub.code):
            try:
                nets.append(await services.networks.get(f.code))
            except NotFoundError:
                continue  # a feeder without a drawn network
        if not nets:
            raise NotFoundError(f"Substation {sub.code} has no feeder with a network")
        library = await services.store.library()
        keys = referenced_equipment(nets) | scenario_equipment(library, scenario)
        equipment = [e.model_dump(mode="json", exclude={"raw"}) for e in library.items if e.key in keys]
        body: dict[str, Any] = {"equipment": equipment}
        if len(nets) == 1:
            body["network"] = nets[0].model_dump(mode="json")
        else:
            body["networks"] = [n.model_dump(mode="json") for n in nets]
            body["substation"] = {
                "id": sub.code,
                "code": sub.code,
                "name": sub.name,
                "kvll": sub.voltage_secondary_kv,
            }
            if sub.location:
                body["substation"]["lonlat"] = list(sub.location)
            body["substation"] |= await _infeed(services, sub.code, sub.voltage_secondary_kv)
        return body | await _measured(services, nets)

    async def submit(self, body: dict[str, Any], what_if: bool) -> dict[str, Any]:
        """Queue a study and wait up to ``sync_wait`` seconds. Returns the result, or ``{study_id, status}``."""
        return await self._run("/what-if" if what_if else "/studies", body)

    async def rerun(self, study_id: str, inputs: dict[str, Any]) -> dict[str, Any]:
        """An earlier study again, as a new one, on the network in ``inputs`` (:meth:`payload`)."""
        # without load curves today, those of the earlier study must not stay
        return await self._run(f"/studies/{study_id}/rerun", {"profiles": None} | inputs)

    async def _run(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        response = await self._call("POST", path, json=body, params={"wait": min(self.sync_wait, 20.0)})
        result = response.json()
        while (
            result.get("status") in ("queued", "running") and time.perf_counter() - started < self.sync_wait
        ):
            await asyncio.sleep(0.5)
            result = await self.get(result["study_id"])
        log.info("grid study", path=path, study_id=result.get("study_id"), status=result.get("status"),
                 seconds=round(time.perf_counter() - started, 2))  # fmt: skip
        return result

    async def get(self, study_id: str) -> dict[str, Any]:
        return (await self._call("GET", f"/studies/{study_id}")).json()

    async def runs(self, feeder: str, limit: int = 20) -> list[dict[str, Any]]:
        """Summaries of a feeder's studies, newest first."""
        return (await self._call("GET", "/studies", params={"feeder": feeder, "limit": limit})).json()

    async def revision(self, inputs: dict[str, Any]) -> str | None:
        """The ``input_revision`` a study of this network would have; ``None`` from a service before 0.2."""
        body = {k: inputs[k] for k in ("network", "networks", "equipment", "substation") if k in inputs}
        try:
            return (await self._call("POST", "/revision", json=body)).json()["input_revision"]
        except NotFoundError:
            return None

    async def overlay(self, study_id: str, name: str, level: float | None = None) -> dict[str, Any]:
        params = {"level": level} if level is not None else None
        return (await self._call("GET", f"/studies/{study_id}/overlays/{name}", params=params)).json()

    async def elements(self, study_id: str, **query: Any) -> dict[str, Any]:
        """Rows of a study's results table (gridwright-study ``docs/results-table.md``)."""
        params = {k: v for k, v in query.items() if v is not None}
        if params.get("ids"):
            params["ids"] = ",".join(str(x) for x in params["ids"])
        if params.get("where"):
            params["where"] = [f"{k}:{v}" for k, v in params["where"].items()]
        return (await self._call("GET", f"/studies/{study_id}/elements", params=params)).json()


#: Scenario operations that name equipment, and the library types it may be.
_NAMED_BY = {
    "replace_conductor": (EquipmentType.CABLE, EquipmentType.OVERHEAD_LINE),
    "replace_transformer": (EquipmentType.TRANSFORMER,),
}


def scenario_equipment(
    library: EquipmentLibrary, scenario: dict[str, Any] | None
) -> set[tuple[EquipmentType, str]]:
    """Library items a scenario asks for: they need not be in use on the feeder. An id is found whatever its case
    (and corrected in ``scenario``); an unknown one is refused here, with the closest ids."""
    keys: set[tuple[EquipmentType, str]] = set()
    for edit in (scenario or {}).get("edits") or []:
        types = _NAMED_BY.get(str(edit.get("op")), ()) if isinstance(edit, dict) else ()
        wanted = str(edit.get("equipment_id") or "") if types else ""
        if not wanted:
            continue
        items = [e for e in library.items if e.type in types]
        hits = [e for e in items if e.id == wanted] or [e for e in items if e.id.lower() == wanted.lower()]
        if not hits:
            raise ValidationFailedError(
                f"The equipment library has no {' or '.join(t.value.replace('_', ' ') for t in types)} "
                f"{wanted!r}. " + _closest(wanted, [e.id for e in items]),
                details={"equipment_id": wanted},
            )
        edit["equipment_id"] = hits[0].id
        keys |= {e.key for e in hits if e.id == hits[0].id}
    return keys


def _closest(wanted: str, ids: list[str]) -> str:
    low = {i.lower(): i for i in ids}
    close = difflib.get_close_matches(wanted.lower(), list(low), n=5, cutoff=0.5)
    words = [w for w in wanted.lower().replace("-", "_").split("_") if len(w) > 1]
    close += [k for k in low if words and all(w in k for w in words) and k not in close]
    if close:
        return "Closest: " + ", ".join(low[k] for k in close[:5])
    return "Look one up with search_equipment"


async def _measured(services: Services, nets: list[FeederNetwork]) -> dict[str, Any]:
    """``profiles`` of a request: 24 hourly multipliers from the imported load curves, ``{}`` without any.

    ``load`` is a working day of the feeders (weighted by their load); ``saturday``, ``sunday`` and the consumer
    classes can be chosen by name in a study's options.
    """
    records = await services.store.load_profiles([n.feeder_code for n in nets])
    weight = {n.feeder_code: sum(ld.kva for ld in n.loads) for n in nets}
    out: dict[str, list[float]] = {}
    for day, name in (("workday", "load"), ("saturday", "saturday"), ("sunday", "sunday")):
        total = [0.0] * 24
        for r in records:
            if r.owner_kind == "feeder" and r.day_type == day:
                total = [t + weight[r.owner] * v for t, v in zip(total, r.hourly(), strict=True)]
        if (peak := max(total)) > 0:
            out[name] = [round(v / peak, 4) for v in total]
    for r in records:
        if r.owner_kind == "consumer_class" and r.day_type == "workday" and max(r.values) > 0:
            out[r.owner.lower()] = r.hourly()
    return {"profiles": out} if out else {}


async def _infeed(services: Services, substation: str, kv: float) -> dict[str, Any]:
    """The transformers that feed a substation's bus as one, and the fault level of the grid behind them: they
    share the load of the feeders studied together. ``{}`` when the grid model has none."""
    grid = await services.store.grid(substation=substation)
    units = [
        t
        for t in grid.power_transformers
        if t.substation_code == substation
        and t.in_service
        and abs(t.secondary_kv - kv) < 0.1 * kv
        and t.x_pct
    ]
    if not units:
        return {}
    mva = sum(t.rated_mva for t in units)
    x = mva / sum(t.rated_mva / (t.x_pct or 1.0) for t in units)  # in parallel, on their total rating
    r = sum(t.rated_mva * (t.r_pct or 0.0) for t in units) / mva
    out: dict[str, Any] = {
        "kva": round(mva * 1000),
        "z_pct": round(math.hypot(r, x), 3),
        "hv_kv": units[0].primary_kv,
    }
    if r > 0:
        out["x_r"] = round(x / r, 1)
    if losses := sum(t.no_load_loss_kw or 0.0 for t in units):
        out["no_load_loss_kw"] = round(losses, 2)
    fault = next((v for t in units if (v := t.attributes.get("grid_fault_mva_assumed"))), None)
    return {"transformer": out} | ({"mva_sc": float(fault)} if fault else {})


def _pick(m: dict[str, Any] | None) -> dict[str, Any] | None:
    return {k: m[k] for k in DIGEST_KEYS if k in m} if m else None


def study_digest(result: dict[str, Any], top: int = 5) -> dict[str, Any]:
    """What the language model sees of a study result (the card and the map get the full result)."""
    if result.get("status") != "done":
        keep = ("study_id", "status", "progress", "error", "error_code", "error_details")
        return {k: result[k] for k in keep if result.get(k)}
    out: dict[str, Any] = {
        "study_id": result["study_id"],
        "status": "done",
        "feeder": result.get("feeder"),
        "study_types": result.get("study_types"),
        "levels": result.get("levels"),
        "summary": _pick(result.get("summary")),
    }
    for key in ("input_revision", "created", "rerun_of", "network_state"):
        if result.get(key):
            out[key] = result[key]
    if result.get("capacity"):
        out["capacity"] = {}
        for name, case in result["capacity"].items():
            compact = dict(case)
            for field in ("isolated_nodes", "isolated_loads", "open_boundaries"):
                values = case.get(field) or []
                compact[field] = values[:top]
                compact[f"{field}_count"] = len(values)
            out["capacity"][name] = compact
    if "delta" in result:
        out["scenario_name"] = result.get("scenario_name")
        out["base"] = _pick(result.get("base"))
        out["delta"] = {k: v for k, v in result["delta"].items() if k in DIGEST_KEYS}
        out["resolved"] = [{k: v for k, v in r.items() if k not in ("nodes", "elements")}
                           for r in result.get("resolved", [])]  # fmt: skip
        out["violations_new"] = [
            {"rule_id": f["rule_id"], "message": f["message"]}
            for f in (result.get("violations_new") or [])[:top]
        ]
        out["violations_cleared"] = len(result.get("violations_cleared") or [])
        # values the service chose for the scenario because the question did not give them
        out["scenario_defaults"] = [
            {k: a.get(k) for k in ("field", "value", "reason")}
            for a in result.get("assumptions") or []
            if str(a.get("element", "")).startswith("scenario:")
        ]
        if other := result.get("compared_with"):
            out["compared_with"] = {
                **{k: other.get(k) for k in ("study_id", "scenario_name", "same_network")},
                "by_level": {
                    k: {
                        "other": _pick(v["other"]),
                        "delta": {kk: vv for kk, vv in v["delta"].items() if kk in DIGEST_KEYS},
                    }
                    for k, v in other["by_level"].items()
                },
            }
        if sweep := (result.get("details") or {}).get("sweep"):
            out["sweep"] = {
                k: sweep.get(k)
                for k in ("op", "field", "unit", "first_break", "titles", "largest_without_new_violation")
            }
        levels = result.get("by_level") or {}
        if len(levels) > 1:
            out["by_level"] = {k: _pick(v.get("scenario")) for k, v in levels.items()}
    out["violations_by_rule"] = result.get("violations_by_rule")
    out["violations_top"] = [
        {"rule_id": f["rule_id"], "message": f["message"]} for f in (result.get("violations") or [])[:top]
    ]
    growth = (result.get("details") or {}).get("load_growth")
    if growth:
        out["load_growth_first_binding_factor"] = growth["first_binding_factor"]
    if result.get("by_feeder"):
        out["feeders"] = result.get("feeders")
        out["by_feeder"] = {c: {k: v for k, v in f.items() if k in BY_FEEDER_KEYS}
                            for c, f in result["by_feeder"].items()}  # fmt: skip
        out["ties"] = list((result.get("merge") or {}).get("ties") or {})
    out["recommendations"] = [
        {"title": r["title"], "effect": r.get("effect"),
         **({"economics": {k: r["economics"][k] for k in ("currency", "annual_benefit", "capex",
                                                           "simple_payback_years", "npv")}}
            if r.get("economics") else {})}
        for r in result.get("recommendations", [])
    ]  # fmt: skip
    bess = (result.get("details") or {}).get("bess_siting")
    if bess:
        out["per_count"] = bess.get("per_count")
    table = result.get("table")
    if table:
        out["table"] = {"title": table["title"], "columns": table["columns"],
                        "rows": [r["cells"] for r in table["rows"][:8]], "total_rows": len(table["rows"])}  # fmt: skip
    if warnings := (result.get("diagnostics") or {}).get("warnings"):
        out["warnings"] = warnings
    if result.get("tables"):
        out["tables"] = result["tables"]["kinds"]
    out["overlays"] = sorted(result.get("overlays", {}))
    out["primary_overlay"] = result.get("primary_overlay")
    out["assumptions"] = len(result.get("assumptions") or [])
    return out
