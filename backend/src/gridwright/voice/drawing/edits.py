"""How the feeder is changed for someone drawing by voice (docs/voice-agent.md section 8).

A reply's edits are tried out on a draft (:class:`~gridwright.voice.drawing.draft.Draft`) of the feeder as it is stored
now, and applied as one batch: one entry in the history (actor ``voice``), which one "undo" takes back. A change that was
not drawn here (another person's, the assistant's, one from before a restart) is read back before it is undone.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

from gridwright.core.errors import GridPlanError, NotFoundError, ValidationFailedError
from gridwright.core.logging import get_logger
from gridwright.domain.enums import DeviceType
from gridwright.services.container import Services
from gridwright.store.base import CommandRecord
from gridwright.voice.context import ScreenContext
from gridwright.voice.drawing.draft import Draft
from gridwright.voice.drawing.errors import DrawError
from gridwright.voice.drawing.picker import Picker
from gridwright.voice.drawing.state import STEPS_MAX, DrawState, Pending, Undone

log = get_logger(__name__)
ACTOR = "voice"
VALIDATE_AFTER_S = 2.0  # the steps of a drawing follow each other quickly: one validation for them is enough
SUMMARY_MAX = 160
Bars = dict[str, str | None]  # busbar node -> "vertical", "horizontal", or None: as the layout has it


class Edits:
    def __init__(self, services: Services) -> None:
        self.services = services
        self._validations: dict[str, asyncio.Task[None]] = {}

    async def draft(self, state: DrawState, screen: ScreenContext, *, on_sight: bool = False) -> Draft:
        """The feeder on screen as it is stored now, to draw on; ``on_sight``: from a picture."""
        services, feeder = self.services, screen.active_feeder or ""
        try:
            net = await services.networks.get(feeder)
            library = await services.store.library()
            nominal_kv = await self.nominal_kv(feeder)
        except GridPlanError as exc:
            log.warning("voice: feeder not loaded", feeder=feeder, error=exc.message[:200])
            raise DrawError("I could not load this feeder") from exc
        params = services.networks.params
        return Draft(
            net,
            Picker(
                library,
                typical=self._typical(),
                fuse_window=(params.fuse_ratio_min, params.fuse_ratio_max),
            ),
            state if state.feeder == feeder else DrawState(feeder),
            screen,
            nominal_kv=nominal_kv,
            confirm_changes=services.settings.voice_agent_confirm_changes,
            on_sight=on_sight,
        )

    async def nominal_kv(self, feeder: str) -> float:
        try:
            return (await self.services.networks.feeder(feeder)).voltage_kv
        except NotFoundError:  # a network without an entry in the hierarchy
            return self.services.networks.params.nominal_kv

    def _typical(self) -> list[str]:
        """The utility's usual equipment, the most usual first: what the design profile names, then what is used most."""
        profile = self.services.profile
        used: Counter[str] = Counter()
        for counts in (profile.get("equipment_usage") or {}).values():
            used.update(counts)
        named = [str(e) for e in (profile.get("typical") or {}).values() if e]
        return [*named, *(e for e, _ in used.most_common())]

    async def apply(
        self, draft: Draft, state: DrawState, screen: ScreenContext, thread_id: str | None = None
    ) -> None:
        """Store what was drawn, as one step of the history. A :class:`DrawError` when it cannot be: nothing is stored."""
        record_id = None
        if draft.commands:
            try:
                result = await self.services.networks.apply(
                    draft.feeder,
                    draft.commands,
                    actor=ACTOR,
                    thread_id=thread_id,
                    summary=f"Voice: {draft.did}",
                    validate_after=False,
                )
            except (
                ValidationFailedError,
                NotFoundError,
            ) as exc:  # it was drawn on an older state of the feeder
                log.warning("voice: edit no longer fits", feeder=draft.feeder, error=exc.message[:200])
                raise DrawError("The feeder has changed meanwhile. Say it again") from exc
            except (
                Exception
            ) as exc:  # the database: said to the user, not sent on to the chat to be done twice
                log.exception("voice: edit not stored", feeder=draft.feeder)
                raise DrawError("The change could not be saved") from exc
            record_id = result.record_id
            self._validate_later(draft.feeder, thread_id)
        state.commit(draft, record_id, screen, await self._draw_bars(draft.feeder, draft.bars))

    async def _draw_bars(self, feeder: str, bars: Bars) -> Bars:
        """Draw busbars vertical or horizontal; returns how they were drawn. The network does not depend on it, so a
        diagram that cannot be stored is logged and no more."""
        if not bars or self.services.sld is None:
            return {}
        try:
            return await self.services.sld.draw_bars(feeder, bars)
        except Exception:
            log.exception("voice: busbars not turned", feeder=feeder)
            return {}

    # ------------------------------------------------------------------ undo
    async def undo(
        self, state: DrawState, screen: ScreenContext, steps: int = 1, thread_id: str | None = None
    ) -> Undone:
        """Take back the last ``steps`` changes. What was drawn here goes at once; a change that was not is read back."""
        feeder = screen.active_feeder
        if not feeder:
            return Undone("Open a feeder first")
        steps_here = state.steps if state.feeder == feeder else []
        done: list[str] = []
        back: list[str] = []
        note = ""
        while len(done) < min(steps, STEPS_MAX):
            step = steps_here[-1] if steps_here else None
            if step is None or step.record_id is not None:
                try:
                    record = await self.services.networks.undoable(feeder)
                    if step is not None and step.record_id is not None and step.record_id > record.id:
                        state.undone(screen)  # taken back already, in the chat or with a button
                        continue
                    if step is None or record.id != step.record_id:
                        if done:
                            note = "The change before that was not drawn here"
                            break
                        question = f"{_last_change(record)}. Undo it?"
                        return Undone(question, pending=Pending(question, undo=record.id))
                    back = await self._take_back(record, thread_id) or back
                except GridPlanError as exc:
                    note = _not_undone(exc)
                    break
            await self._draw_bars(feeder, step.bars)
            state.undone(screen)
            done.append(step.what)
        if not done:
            return Undone(note)
        if back:
            state.points_at(tuple(back), screen)
        said = " · ".join([f"Undone: {'; '.join(done)}", *([note] if note else [])])
        return Undone(said, changed=True, drawn=state.refs())

    async def undo_record(
        self, record_id: int, state: DrawState, screen: ScreenContext, thread_id: str | None = None
    ) -> Undone:
        """Take back the change that was read back, if it still is the last one."""
        feeder = state.feeder or ""
        try:
            record = await self.services.networks.undoable(feeder)
            if record.id != record_id:
                return Undone("The feeder has changed meanwhile. Say undo again")
            back = await self._take_back(record, thread_id)
        except GridPlanError as exc:
            return Undone(_not_undone(exc))
        if back:
            state.points_at(tuple(back), screen)
        return Undone(f"Undone: {_plain(record)}", changed=True, drawn=state.refs())

    async def _take_back(self, record: CommandRecord, thread_id: str | None) -> list[str]:
        """Undo the last change, ``record``; returns the refs of the devices that came back or were changed back."""
        feeder = record.feeder_code
        await self.services.networks.undo(feeder, actor=ACTOR, validate_after=False)
        self._validate_later(feeder, thread_id)
        touched: set[tuple[str, str]] = set()
        for cmd in record.inverse:
            devices = [cmd] if cmd["op"] == "update_device" else cmd.get("devices", [])
            loads = [cmd["load"]] if cmd["op"] == "add_load" else cmd.get("loads", [])
            touched |= {(d["type"], d["id"]) for d in devices}
            touched |= {(DeviceType.SPOT_LOAD.value, ld["device_id"]) for ld in loads}
        if not touched:
            return []
        net = await self.services.networks.get(feeder)
        return [
            f"section:{d.section_id}" if d.type.is_conductor else d.uid
            for d in net.devices
            if (d.type.value, d.id) in touched
        ]

    # ------------------------------------------------------------------ validation
    def _validate_later(self, feeder: str, thread_id: str | None) -> None:
        """Validate the feeder in the background, as every other edit does at once, so that the answer is not held up."""
        running = self._validations.get(feeder)
        if running is not None:
            running.cancel()
        self._validations[feeder] = asyncio.create_task(self._validate(feeder, thread_id))

    async def _validate(self, feeder: str, thread_id: str | None) -> None:
        await asyncio.sleep(VALIDATE_AFTER_S)
        try:
            await self.services.networks.validate(feeder, trigger="edit", actor=ACTOR, thread_id=thread_id)
        except Exception:
            log.exception("voice: validation failed", feeder=feeder)

    async def aclose(self) -> None:
        running: list[asyncio.Task[Any]] = [t for t in self._validations.values() if not t.done()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


def _plain(record: CommandRecord) -> str:
    return record.summary.removeprefix("Voice: ")[:SUMMARY_MAX]


def _last_change(record: CommandRecord) -> str:
    made = "was" if record.actor == ACTOR else "was not made by voice:"
    return f'The last change {made} "{_plain(record)}"'


def _not_undone(exc: GridPlanError) -> str:
    if isinstance(exc, NotFoundError):
        return "There is nothing to undo on this feeder"
    if isinstance(exc, ValidationFailedError):
        return "That cannot be undone"
    return "The change could not be undone"
