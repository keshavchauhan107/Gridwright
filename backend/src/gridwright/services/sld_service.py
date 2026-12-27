"""Single-line diagrams of feeders: serve, save, re-layout (docs/sld-document.md, section 7).

The diagram (a :class:`~gridwright.sld.document.DiagramFile`) is stored beside the network
(``Store.get_diagram`` / ``save_diagram``). Every read renders it against the current network
(:func:`gridwright.sld.render.render`), so network edits made anywhere (map tools, the agent, imports) appear
on the SLD, and the result is stored when it changed: an SLD is only drawn from stored coordinates.

A save goes the other way: :func:`gridwright.sld.sync.plan` reads what the diagram changes in the network,
the commands are applied through :class:`NetworkService` (audit, undo, validation), and the stored diagram
is the planner's own drawing with the refs of what was created, reconciled with the new network.

A feeder without a stored diagram gets the automatic layout on its first view. The SLD view never shows the
drawing a feeder was imported from: a stored diagram laid out over a drawing (``sketch`` source, or any
underlay) is replaced by the automatic layout. The drawing and the SLD superimposed on it belong to the
sketch review only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel, Field

from gridwright.core.errors import ConflictError, ValidationFailedError
from gridwright.core.logging import get_logger
from gridwright.services.network_service import NetworkService
from gridwright.sld.document import DiagramFile, SldSource
from gridwright.sld.layout import auto_layout
from gridwright.sld.render import bar_directions, relayout, render, turned
from gridwright.sld.sync import annotate, plan
from gridwright.store.base import Store

log = get_logger(__name__)


class SldView(BaseModel):
    """What the SLD editor opens: the diagram, reconciled with the network."""

    feeder_code: str
    revision: int
    diagram: DiagramFile


class SldSaveResult(BaseModel):
    """The stored diagram after a save (new items have refs and ids) and what the save changed."""

    feeder_code: str
    revision: int
    diagram: DiagramFile
    network_changed: bool = False
    commands: int = Field(default=0, description="Number of network edit commands the save applied")
    summary: list[str] = Field(default_factory=list, description="What changed in the network, one line each")
    notes: list[str] = Field(default_factory=list, description="Things drawn that were not applied, and why")
    record_id: int | None = Field(default=None, description="History record of the network change (undo)")
    findings: dict[str, Any] | None = Field(
        default=None, description="Validation summary of the changed network (absent when it did not change)"
    )


class SldService:
    def __init__(self, store: Store, networks: Callable[[], NetworkService]) -> None:
        self.store = store
        self._networks = networks

    async def get(self, feeder_code: str) -> SldView:
        net = await self.store.get_network(feeder_code)
        stored = await self.store.get_diagram(feeder_code)
        library = await self.store.library()
        if stored is not None and _over_drawing(stored):
            diagram = auto_layout(net, library).stamp(revision=stored.revision + 1)
            await self.store.save_diagram(diagram)
            log.info("sld drawn over its drawing replaced by the automatic layout", feeder=feeder_code)
            return _view(diagram)
        diagram = render(net, stored, library)
        if stored is not None:
            diagram.stamp(revision=stored.revision)
        if not diagram.same_as(stored):
            if stored is not None:
                diagram.stamp(revision=stored.revision + 1)
            await self.store.save_diagram(diagram)
        return _view(diagram)

    async def save(
        self, feeder_code: str, diagram: DiagramFile, *, base_revision: int | None = None
    ) -> SldSaveResult:
        """Store a diagram edited in the SLD editor and apply what it changes in the network."""
        named = diagram.meta.gridplan.feeder_code if diagram.meta and diagram.meta.gridplan else ""
        if named and named != feeder_code:
            raise ValidationFailedError(f"The diagram belongs to {named}, not {feeder_code}")
        current = await self.get(feeder_code)
        if base_revision is not None and base_revision != current.revision:
            raise ConflictError(
                f"The diagram of {feeder_code} changed (revision {current.revision}); reload it",
                details={"revision": current.revision},
            )
        net = await self.store.get_network(feeder_code)
        edited = diagram.model_copy(deep=True).stamp(
            feeder_code=feeder_code, source=SldSource.USER, underlay=None, revision=current.revision
        )
        result = plan(net, edited)  # DiagramMappingError (422) when it cannot be mapped
        change = None
        if result.commands:
            change = await self._networks().apply(
                feeder_code,
                result.commands,
                actor="user",
                summary=f"Single-line diagram: {len(result.commands)} edit(s)",
            )
            net = await self.store.get_network(feeder_code)
        stored = render(net, annotate(edited, result), await self.store.library())
        stored.stamp(revision=current.revision + 1, source=SldSource.USER)
        await self.store.save_diagram(stored)
        return SldSaveResult(
            feeder_code=feeder_code,
            revision=stored.revision,
            diagram=stored,
            network_changed=bool(result.commands),
            commands=len(result.commands),
            summary=result.summary,
            notes=result.notes,
            record_id=change.record_id if change else None,
            findings=change.validation if change else None,
        )

    async def relayout(self, feeder_code: str) -> SldView:
        """Replace the diagram with the automatic layout (drawing-only items and annotations are kept)."""
        net = await self.store.get_network(feeder_code)
        stored = await self.store.get_diagram(feeder_code)
        revision = stored.revision + 1 if stored is not None else 0
        if stored is not None and _over_drawing(stored):
            stored = None  # nothing of a diagram drawn over its drawing fits the automatic layout
        diagram = relayout(net, stored, await self.store.library()).stamp(revision=revision)
        await self.store.save_diagram(diagram)
        return _view(diagram)

    async def draw_bars(self, feeder_code: str, bars: Mapping[str, str | None]) -> dict[str, str | None]:
        """Draw the busbars at these nodes "vertical" or "horizontal" (None: as the layout has them, but as busbars).
        Returns how they were drawn before, None for a node that was no busbar: calling this with it takes it back."""
        net = await self.store.get_network(feeder_code)
        stored = await self.store.get_diagram(feeder_code)
        revision = stored.revision + 1 if stored is not None else 0
        if stored is not None and _over_drawing(stored):
            stored = None
        drawn = bar_directions(stored)
        nodes = {n.id for n in net.nodes}
        here = {node: how for node, how in bars.items() if node in nodes}
        diagram = turned(net, stored, here, await self.store.library())
        if stored is None or not diagram.stamp(revision=stored.revision).same_as(stored):
            await self.store.save_diagram(diagram.stamp(revision=revision))
        return {node: drawn.get(node) for node in bars}


def _view(diagram: DiagramFile) -> SldView:
    return SldView(feeder_code=diagram.feeder_code, revision=diagram.revision, diagram=diagram)


def _over_drawing(diagram: DiagramFile) -> bool:
    """Laid out over the drawing it was read from (that layout belongs to the sketch review)."""
    return diagram.source is SldSource.SKETCH or diagram.underlay is not None
