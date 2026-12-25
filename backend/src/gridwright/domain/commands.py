"""Edit commands: the only way a feeder network changes.

Chat agents, the builder and the manual UI all produce the same typed commands. Applying a command
returns its inverse, so every batch can be undone, and every change is auditable and replayable.
A batch is atomic: it is applied to a copy and only committed if every command succeeds.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from gridwright.core.errors import ValidationFailedError
from gridwright.domain.enums import DeviceLocation, DeviceType, Phase, SwitchState
from gridwright.domain.geometry import LonLat
from gridwright.domain.network import CustomerLoad, Device, FeederNetwork, Node, Section, Source
from gridwright.domain.properties import SETTINGS_KEY, SettingsError, merge_settings


class CommandError(ValidationFailedError):
    pass


class _Cmd(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AddNode(_Cmd):
    op: Literal["add_node"] = "add_node"
    node: Node


class UpdateNode(_Cmd):
    op: Literal["update_node"] = "update_node"
    id: str
    lonlat: LonLat | None = None
    label: str | None = None
    clear_lonlat: bool = False


class RemoveNode(_Cmd):
    op: Literal["remove_node"] = "remove_node"
    id: str


class AddSection(_Cmd):
    op: Literal["add_section"] = "add_section"
    section: Section


class UpdateSection(_Cmd):
    op: Literal["update_section"] = "update_section"
    id: str
    phase: Phase | None = None
    vertices: list[LonLat] | None = None


class RemoveSection(_Cmd):
    """Removes the section and every device on it."""

    op: Literal["remove_section"] = "remove_section"
    id: str


class AddDevice(_Cmd):
    op: Literal["add_device"] = "add_device"
    device: Device


class UpdateDevice(_Cmd):
    op: Literal["update_device"] = "update_device"
    type: DeviceType
    id: str
    equipment_id: str | None = None
    state: SwitchState | None = None
    phase: Phase | None = None
    length_m: float | None = Field(default=None, ge=0)
    location: DeviceLocation | None = None
    label: str | None = None
    attributes: dict[str, Any] | None = Field(
        default=None, description="Replaces the attributes; the device's settings are kept (use ``settings``)"
    )
    settings: dict[str, Any] | None = Field(
        default=None,
        description="Per-device settings merged into attributes['settings']; a null value removes the key "
        "(back to the default). Keys and ranges: gridwright.domain.properties",
    )


class RemoveDevice(_Cmd):
    op: Literal["remove_device"] = "remove_device"
    type: DeviceType
    id: str


class AddLoad(_Cmd):
    op: Literal["add_load"] = "add_load"
    load: CustomerLoad


class RemoveLoad(_Cmd):
    op: Literal["remove_load"] = "remove_load"
    device_id: str
    customer_id: str


class SetSource(_Cmd):
    op: Literal["set_source"] = "set_source"
    source: Source | None


class SetHead(_Cmd):
    op: Literal["set_head"] = "set_head"
    node_id: str


class Restore(_Cmd):
    """Internal inverse used for compound removals: re-adds several elements at once."""

    op: Literal["restore"] = "restore"
    nodes: list[Node] = Field(default_factory=list)
    sections: list[Section] = Field(default_factory=list)
    devices: list[Device] = Field(default_factory=list)
    loads: list[CustomerLoad] = Field(default_factory=list)


Command = Annotated[
    AddNode
    | UpdateNode
    | RemoveNode
    | AddSection
    | UpdateSection
    | RemoveSection
    | AddDevice
    | UpdateDevice
    | RemoveDevice
    | AddLoad
    | RemoveLoad
    | SetSource
    | SetHead
    | Restore,
    Field(discriminator="op"),
]
COMMAND_ADAPTER: TypeAdapter[Command] = TypeAdapter(Command)
COMMANDS_ADAPTER: TypeAdapter[list[Command]] = TypeAdapter(list[Command])


def _explicit(cmd: BaseModel, fields: tuple[str, ...]) -> dict[str, Any]:
    """Fields the caller set explicitly (an explicit ``None`` clears a nullable field)."""
    return {f: getattr(cmd, f) for f in fields if f in cmd.model_fields_set}


class Editor:
    """Applies commands to a network with O(1) lookups. Use :func:`apply_batch` for atomic batches."""

    def __init__(self, net: FeederNetwork) -> None:
        self.feeder_code = net.feeder_code
        self.head_node_id = net.head_node_id
        self.source = net.source
        self.nodes: dict[str, Node] = {n.id: n for n in net.nodes}
        self.sections: dict[str, Section] = {s.id: s for s in net.sections}
        self.devices: dict[tuple[DeviceType, str], Device] = {(d.type, d.id): d for d in net.devices}
        self.loads: dict[tuple[str, str], CustomerLoad] = {
            (ld.device_id, ld.customer_id): ld for ld in net.loads
        }

    # ------------------------------------------------------------------ helpers
    def _sections_at(self, node_id: str) -> list[str]:
        return [s.id for s in self.sections.values() if node_id in (s.from_node, s.to_node)]

    def _devices_on(self, section_id: str) -> list[Device]:
        return [d for d in self.devices.values() if d.section_id == section_id]

    def network(self) -> FeederNetwork:
        return FeederNetwork(
            feeder_code=self.feeder_code,
            head_node_id=self.head_node_id,
            source=self.source,
            nodes=list(self.nodes.values()),
            sections=list(self.sections.values()),
            devices=list(self.devices.values()),
            loads=list(self.loads.values()),
        )

    # ------------------------------------------------------------------ apply
    def apply(self, cmd: _Cmd) -> list[_Cmd]:
        """Apply one command and return the commands that undo it (in order)."""
        match cmd:
            case AddNode(node=node):
                if node.id in self.nodes:
                    raise CommandError(f"Node {node.id!r} already exists")
                self.nodes[node.id] = node
                return [RemoveNode(id=node.id)]
            case UpdateNode():
                node = self._node(cmd.id)
                before = UpdateNode(id=node.id, lonlat=node.lonlat, label=node.label)
                changes: dict[str, Any] = _explicit(cmd, ("lonlat", "label"))
                if cmd.clear_lonlat:
                    changes["lonlat"] = None
                self.nodes[node.id] = node.model_copy(update=changes)
                return [before]
            case RemoveNode(id=node_id):
                node = self._node(node_id)
                if self._sections_at(node_id):
                    raise CommandError(f"Node {node_id!r} still has sections; remove them first")
                if node_id == self.head_node_id:
                    raise CommandError("The head node cannot be removed")
                del self.nodes[node_id]
                return [AddNode(node=node)]
            case AddSection(section=s):
                if s.id in self.sections:
                    raise CommandError(f"Section {s.id!r} already exists")
                for n in (s.from_node, s.to_node):
                    self._node(n)
                if s.from_node == s.to_node:
                    raise CommandError("A section cannot start and end at the same node")
                self.sections[s.id] = s
                return [RemoveSection(id=s.id)]
            case UpdateSection():
                s = self._section(cmd.id)
                before_section = UpdateSection(id=s.id, phase=s.phase, vertices=list(s.vertices))
                changes = {k: v for k, v in _explicit(cmd, ("phase", "vertices")).items() if v is not None}
                self.sections[s.id] = s.model_copy(update=changes)
                return [before_section]
            case RemoveSection(id=sid):
                s = self._section(sid)
                devices = self._devices_on(sid)
                device_ids = {d.id for d in devices if d.type is DeviceType.SPOT_LOAD}
                loads = [ld for ld in self.loads.values() if ld.device_id in device_ids]
                for d in devices:
                    del self.devices[(d.type, d.id)]
                for ld in loads:
                    del self.loads[(ld.device_id, ld.customer_id)]
                del self.sections[sid]
                return [Restore(sections=[s], devices=devices, loads=loads)]
            case AddDevice(device=d):
                if (d.type, d.id) in self.devices:
                    raise CommandError(f"Device {d.uid!r} already exists")
                self._section(d.section_id)
                self.devices[(d.type, d.id)] = d
                return [RemoveDevice(type=d.type, id=d.id)]
            case UpdateDevice():
                d = self._device(cmd.type, cmd.id)
                old_settings: dict[str, Any] = dict(d.attributes.get(SETTINGS_KEY) or {})
                settings = old_settings
                if cmd.settings:
                    try:
                        settings = merge_settings(d.type, old_settings, cmd.settings)
                    except SettingsError as exc:
                        raise CommandError(f"{d.uid}: {exc}", details={"device": d.uid}) from exc
                before_device = UpdateDevice(
                    type=d.type,
                    id=d.id,
                    equipment_id=d.equipment_id,
                    state=d.state,
                    phase=d.phase,
                    length_m=d.length_m,
                    location=d.location,
                    label=d.label,
                    attributes={k: v for k, v in d.attributes.items() if k != SETTINGS_KEY},
                )
                if settings != old_settings:
                    before_device.settings = {k: old_settings.get(k) for k in {*old_settings, *settings}}
                changes = _explicit(cmd, ("equipment_id", "phase", "length_m", "label"))
                changes |= {k: v for k, v in _explicit(cmd, ("state", "location")).items() if v is not None}
                if cmd.attributes is not None or settings != old_settings:
                    attributes = dict(d.attributes if cmd.attributes is None else cmd.attributes)
                    if (
                        cmd.attributes is not None
                        and attributes.get(SETTINGS_KEY, old_settings) != old_settings
                    ):
                        raise CommandError(
                            f"{d.uid}: settings are written with 'settings', not through 'attributes'",
                            details={"device": d.uid},
                        )
                    attributes.pop(SETTINGS_KEY, None)
                    if settings:
                        attributes[SETTINGS_KEY] = settings
                    changes["attributes"] = attributes
                self.devices[(d.type, d.id)] = d.model_copy(update=changes)
                return [before_device]
            case RemoveDevice(type=t, id=i):
                d = self._device(t, i)
                loads = [ld for ld in self.loads.values() if t is DeviceType.SPOT_LOAD and ld.device_id == i]
                for ld in loads:
                    del self.loads[(ld.device_id, ld.customer_id)]
                del self.devices[(t, i)]
                return [Restore(devices=[d], loads=loads)]
            case AddLoad(load=ld):
                key = (ld.device_id, ld.customer_id)
                if key in self.loads:
                    raise CommandError(f"Load {ld.customer_id!r} on {ld.device_id!r} already exists")
                self._device(DeviceType.SPOT_LOAD, ld.device_id)
                self.loads[key] = ld
                return [RemoveLoad(device_id=ld.device_id, customer_id=ld.customer_id)]
            case RemoveLoad(device_id=dev, customer_id=cust):
                if (dev, cust) not in self.loads:
                    raise CommandError(f"Load {cust!r} on {dev!r} does not exist")
                return [AddLoad(load=self.loads.pop((dev, cust)))]
            case SetSource(source=src):
                before_src = self.source
                if src is not None:
                    self._node(src.node_id)
                self.source = src
                return [SetSource(source=before_src)]
            case SetHead(node_id=node_id):
                self._node(node_id)
                before_head = self.head_node_id
                self.head_node_id = node_id
                return [SetHead(node_id=before_head)]
            case Restore():
                for restored in cmd.nodes:
                    self.nodes[restored.id] = restored
                for s in cmd.sections:
                    self.sections[s.id] = s
                for d in cmd.devices:
                    self.devices[(d.type, d.id)] = d
                for ld in cmd.loads:
                    self.loads[(ld.device_id, ld.customer_id)] = ld
                undo: list[_Cmd] = [
                    RemoveLoad(device_id=ld.device_id, customer_id=ld.customer_id) for ld in cmd.loads
                ]
                undo += [RemoveDevice(type=d.type, id=d.id) for d in cmd.devices]
                undo += [RemoveSection(id=s.id) for s in cmd.sections]
                undo += [RemoveNode(id=n.id) for n in cmd.nodes]
                return undo
        raise CommandError(f"Unsupported command {cmd!r}")

    def _node(self, node_id: str) -> Node:
        try:
            return self.nodes[node_id]
        except KeyError:
            raise CommandError(f"Node {node_id!r} does not exist") from None

    def _section(self, section_id: str) -> Section:
        try:
            return self.sections[section_id]
        except KeyError:
            raise CommandError(f"Section {section_id!r} does not exist") from None

    def _device(self, type_: DeviceType, device_id: str) -> Device:
        try:
            return self.devices[(type_, device_id)]
        except KeyError:
            raise CommandError(f"Device {type_.value}:{device_id} does not exist") from None


def apply_batch(net: FeederNetwork, commands: list[_Cmd]) -> tuple[FeederNetwork, list[_Cmd]]:
    """Apply commands atomically. Returns the new network and the batch that undoes it."""
    editor = Editor(net)
    inverse: list[_Cmd] = []
    for index, cmd in enumerate(commands):
        try:
            inverse = editor.apply(cmd) + inverse
        except CommandError as exc:
            raise CommandError(
                f"Command {index} ({getattr(cmd, 'op', '?')}) failed: {exc.message}", details={"index": index}
            ) from exc
    return editor.network(), inverse


def parse_commands(raw: list[dict[str, Any]]) -> list[_Cmd]:
    return list(COMMANDS_ADAPTER.validate_python(raw))
