"""Feeder network editing, feeder creation from design specs, validation and analysis."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from pydantic import BaseModel, Field

from gridwright.analysis.loadflow import LoadFlowResult, run_load_flow
from gridwright.core.errors import NotFoundError, ValidationFailedError
from gridwright.design.builder import BuildResult, bill_of_quantities, build_feeder
from gridwright.design.spec import FeederDesignSpec
from gridwright.domain.commands import COMMANDS_ADAPTER, _Cmd, apply_batch, parse_commands
from gridwright.domain.enums import DesignStatus, HierarchyLevel, NetworkMode
from gridwright.domain.geometry import haversine_m
from gridwright.domain.hierarchy import Feeder, Substation
from gridwright.domain.network import FeederNetwork
from gridwright.geo.polyline import offset
from gridwright.rules.base import RuleContext, RuleParams
from gridwright.rules.engine import ValidationReport, validate
from gridwright.services.hierarchy_service import HierarchyService
from gridwright.services.rulebook_service import RulebookService
from gridwright.store.base import CommandRecord, Store


class ChangeResult(BaseModel):
    feeder_code: str
    record_id: int | None = None
    summary: dict[str, Any]
    validation: dict[str, Any] | None = None


class CreateResult(BaseModel):
    feeder: Feeder
    summary: dict[str, Any]
    bill_of_quantities: dict[str, Any]
    validation: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)


def _dump(commands: list[_Cmd]) -> list[dict[str, Any]]:
    return [c.model_dump(mode="json", exclude_unset=False) for c in commands]


class NetworkService:
    def __init__(
        self,
        store: Store,
        hierarchy: HierarchyService,
        params: RuleParams | None = None,
        defaults: dict[str, str] | None = None,
        rulebook: RulebookService | None = None,
        practice: dict[str, Any] | None = None,
    ) -> None:
        self.store = store
        self.hierarchy = hierarchy
        self.params = params or RuleParams()
        self.defaults = defaults or {}
        self.rulebook = rulebook or RulebookService()
        self.practice = {
            **(practice or {}),
            "fuse_window": (self.params.fuse_ratio_min, self.params.fuse_ratio_max),
        }
        #: edits applied per feeder: what is derived from a feeder and kept is out of date once its number moves on
        self.changes: Counter[str] = Counter()

    # ------------------------------------------------------------------ reads
    async def get(self, feeder_code: str) -> FeederNetwork:
        return await self.store.get_network(feeder_code)

    async def feeder(self, feeder_code: str) -> Feeder:
        entity = await self.hierarchy.find(HierarchyLevel.FEEDER, feeder_code)
        assert isinstance(entity, Feeder)
        return entity

    # ------------------------------------------------------------------ edits
    async def apply(
        self,
        feeder_code: str,
        commands: Sequence[_Cmd] | Sequence[dict[str, Any]],
        *,
        actor: str = "user",
        thread_id: str | None = None,
        summary: str = "",
        validate_after: bool = True,
    ) -> ChangeResult:
        raw = list(commands)
        cmds: list[_Cmd] = (
            parse_commands([c for c in raw if isinstance(c, dict)])
            if raw and isinstance(raw[0], dict)
            else [c for c in raw if isinstance(c, _Cmd)]
        )
        if not cmds:
            raise ValidationFailedError("No commands to apply")
        net = await self.store.get_network(feeder_code)
        new_net, inverse = apply_batch(net, cmds)
        await self.store.save_network(new_net)
        self.changes[feeder_code] += 1
        record = await self.store.append_commands(
            CommandRecord(
                id=0,
                feeder_code=feeder_code,
                thread_id=thread_id,
                actor=actor,
                summary=summary or f"{len(cmds)} edit(s)",
                commands=_dump(cmds),
                inverse=_dump(inverse),
            )
        )
        report = (
            await self.validate(feeder_code, net=new_net, trigger="edit", actor=actor, thread_id=thread_id)
            if validate_after
            else None
        )
        return ChangeResult(
            feeder_code=feeder_code,
            record_id=record.id,
            summary=new_net.summary(),
            validation=report.summary() if report else None,
        )

    async def undoable(self, feeder_code: str) -> CommandRecord:
        """The change :meth:`undo` would take back; an error when there is none, or when it created the feeder."""
        history = await self.store.history(feeder_code, limit=200)
        record = next((r for r in history if not r.undone and r.actor != "undo"), None)
        if record is None:
            raise NotFoundError(f"Nothing to undo on {feeder_code!r}")
        if record.commands and record.commands[0].get("op") in ("build_feeder", "import_sketch"):
            raise ValidationFailedError("Undoing a feeder creation deletes it; delete the feeder instead")
        return record

    async def undo(
        self, feeder_code: str, *, actor: str = "user", validate_after: bool = True
    ) -> ChangeResult:
        record = await self.undoable(feeder_code)
        inverse = list(COMMANDS_ADAPTER.validate_python(record.inverse))
        result = await self.apply(
            feeder_code,
            inverse,
            actor="undo",
            summary=f"Undo #{record.id}: {record.summary}",
            validate_after=validate_after,
        )
        await self.store.mark_undone(record.id)
        return result

    async def history(self, feeder_code: str, limit: int = 50) -> list[CommandRecord]:
        return await self.store.history(feeder_code, limit)

    # ------------------------------------------------------------------ creation
    async def resolve_spec(self, spec: FeederDesignSpec) -> tuple[FeederDesignSpec, Substation]:
        station = await self.hierarchy.find(HierarchyLevel.SUBSTATION, spec.substation_code)
        assert isinstance(station, Substation)
        if spec.tie is not None and spec.tie.to_lonlat is None:
            other = await self.store.get_network(spec.tie.to_feeder)
            nodes = {n.id: n for n in other.nodes}
            target = nodes.get(spec.tie.to_node) if spec.tie.to_node else None
            if target is None:
                end = spec.destination or (spec.route[-1] if spec.route else None)
                origin = spec.start or station.location
                if end is None and origin is not None:
                    end = offset(origin, 90.0, spec.trunk_length_m)
                located = [n for n in other.nodes if n.lonlat]
                if end and located:
                    target = min(located, key=lambda n: haversine_m(n.lonlat, end))  # type: ignore[arg-type]
                elif other.nodes:
                    target = other.nodes[-1]
            if target is None:
                raise ValidationFailedError(f"Feeder {spec.tie.to_feeder!r} has no node to tie to")
            spec = spec.model_copy(
                update={"tie": spec.tie.model_copy(update={"to_node": target.id, "to_lonlat": target.lonlat})}
            )
        return spec, station

    async def build(self, spec: FeederDesignSpec) -> BuildResult:
        spec, station = await self.resolve_spec(spec)
        h = await self.hierarchy.get()
        library = await self.store.library()
        return build_feeder(spec, library, station, {f.code for f in h.feeders}, self.defaults, self.practice)

    async def create_feeder(
        self, spec: FeederDesignSpec, *, actor: str = "user", thread_id: str | None = None
    ) -> CreateResult:
        result = await self.build(spec)
        await self.store.save_entity(result.feeder)
        await self.store.save_network(result.network)
        await self.store.append_commands(
            CommandRecord(
                id=0,
                feeder_code=result.feeder.code,
                thread_id=thread_id,
                actor=actor,
                summary=f"Built feeder {result.feeder.code} ({len(result.commands)} commands)",
                commands=[{"op": "build_feeder", "spec": spec.model_dump(mode="json")}],
            )
        )
        report = await self.validate(
            result.feeder.code,
            net=result.network,
            feeder=result.feeder,
            trigger="create",
            actor=actor,
            thread_id=thread_id,
        )
        return CreateResult(
            feeder=result.feeder,
            summary=result.network.summary(),
            bill_of_quantities=result.bill_of_quantities,
            validation=report.summary(),
            warnings=result.warnings,
        )

    async def set_status(self, feeder_code: str, status: DesignStatus) -> Feeder:
        feeder = await self.feeder(feeder_code)
        updated = feeder.model_copy(update={"status": status})
        await self.store.save_entity(updated)
        return updated

    async def rename(self, feeder_code: str, name: str) -> Feeder:
        """Change a feeder's display name (its code, and so every reference to it, stays)."""
        name = name.strip()
        if not name:
            raise ValidationFailedError("A feeder name cannot be empty")
        feeder = await self.feeder(feeder_code)
        updated = feeder.model_copy(update={"name": name[:200]})
        await self.store.save_entity(updated)
        return updated

    async def set_mode(self, feeder_code: str, mode: NetworkMode) -> Feeder:
        feeder = await self.feeder(feeder_code)
        updated = feeder.model_copy(update={"mode": mode})
        await self.store.save_entity(updated)
        return updated

    # ------------------------------------------------------------------ validation & analysis
    async def load_flow(self, feeder_code: str, net: FeederNetwork | None = None) -> LoadFlowResult:
        net = net or await self.store.get_network(feeder_code)
        return run_load_flow(net, await self.store.library(), nominal_kv=self.params.nominal_kv)

    async def validate(
        self,
        feeder_code: str,
        *,
        net: FeederNetwork | None = None,
        feeder: Feeder | None = None,
        rule_ids: list[str] | None = None,
        with_load_flow: bool = True,
        trigger: str | None = None,
        actor: str = "system",
        thread_id: str | None = None,
    ) -> ValidationReport:
        """Validate against the effective rule book; with a ``trigger`` the run is recorded in the history."""
        net = net or await self.store.get_network(feeder_code)
        try:
            feeder = feeder or await self.feeder(feeder_code)
        except NotFoundError:
            feeder = None
        params = self.params.model_copy(update={"nominal_kv": feeder.voltage_kv}) if feeder else self.params
        index = await self.store.node_index()
        library = await self.store.library()
        flows = None
        if with_load_flow and net.head_node_id and net.loads:
            flows = run_load_flow(net, library, nominal_kv=params.nominal_kv)
        ctx = RuleContext(
            net=net,
            library=library,
            params=params,
            feeder=feeder,
            other_feeder_nodes={k: v for k, v in index.items() if k != feeder_code},
            load_flow=flows,
        )
        report = validate(ctx, rule_ids, await self.rulebook.active())
        if trigger is not None:
            await self.rulebook.record(report, trigger, actor, thread_id)
        return report

    async def auto_fix(
        self,
        feeder_code: str,
        rule_ids: list[str] | None = None,
        *,
        actor: str = "agent",
        thread_id: str | None = None,
    ) -> ChangeResult | None:
        report = await self.validate(feeder_code, rule_ids=rule_ids)
        commands: list[dict[str, Any]] = []
        seen: set[str] = set()
        for finding in report.findings:
            for cmd in finding.fix or []:
                key = repr(sorted(cmd.items()))
                if key not in seen:
                    seen.add(key)
                    commands.append(cmd)
        if not commands:
            return None
        return await self.apply(
            feeder_code,
            commands,
            actor=actor,
            thread_id=thread_id,
            summary=f"Auto-fix {len(commands)} finding(s)",
        )

    async def bill_of_quantities(self, feeder_code: str) -> dict[str, Any]:
        return bill_of_quantities(await self.store.get_network(feeder_code))
