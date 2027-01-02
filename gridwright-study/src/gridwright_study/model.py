"""Request and scenario models (mirror ``docs/contracts/*.schema.json``)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

StudyType = Literal[
    "powerflow",
    "load_growth",
    "der_impact",
    "hosting_capacity",
    "capacitor_placement",
    "protection_adequacy",
    "bess_siting",
    "contingency_n1",
    "losses_energy",
    "voltage_regulation",
    "unbalance",
    "harmonics",
    "reliability",
    "motor_starting",
    "protection_coordination",
    "arc_flash",
    "yearly_energy",
    "microgrid_island",
]

IMPLEMENTED: dict[str, str] = {
    "powerflow": "Voltages, loading, losses and limit violations at each load level",
    "load_growth": "Load scaled step by step until each limit binds",
    "der_impact": "A scenario with DER compared with the base case (what-if)",
    "hosting_capacity": "Largest PV each node can take before a limit binds (bisection, real solves)",
    "capacitor_placement": "Capacitor bank locations and sizes that cut losses and lift voltage",
    "protection_adequacy": "Fault duty and reach of breakers, reclosers and fuses from a fault study",
    "bess_siting": "Battery sites, minimum containers and 24-hour schedules for peak reduction (MILP, verified)",
    "losses_energy": "Energy delivered and lost over a day, and the sections that lose the most",
    "contingency_n1": "Each outage: load lost, best tie switch to restore it, overloads on the backfeed",
    "voltage_regulation": "Regulator and capacitor controls over a day, and conservation voltage reduction",
    "unbalance": "Voltage unbalance factor, head phase currents, and laterals to move between phases",
    "harmonics": "Voltage THD per node against IEEE 519 from load spectra, and capacitor resonance",
    "reliability": "Yearly interruptions (SAIFI, SAIDI, CAIDI, ENS) and where an extra fuse or recloser helps most",
    "motor_starting": (
        "Voltage dip when a motor starts (locked-rotor solve per starter), the smallest starter that meets "
        "the limits, and the acceleration from OpenDSS dynamics"
    ),
    "protection_coordination": (
        "Time-current coordination of series breakers, reclosers and fuses (IEC/IEEE relay curves, K/T fuse "
        "links), CTI margins and suggested time dials"
    ),
    "arc_flash": (
        "IEEE 1584-2018 arc-flash incident energy, boundary and PPE category at every node and protective device"
    ),
    "yearly_energy": (
        "A year of energy: load, losses, DER output, peak, hours outside voltage and loading limits and "
        "transformer ageing (representative days or 8760 hourly solves)"
    ),
    "microgrid_island": (
        "Whether the area below a switch or section can run islanded on its DER: hourly balance, battery "
        "energy for an outage, and an island power flow with a grid-forming unit"
    ),
}
PHASE2 = (
    "protection_adequacy",
    "capacitor_placement",
    "hosting_capacity",
    "bess_siting",
    "losses_energy",
    "contingency_n1",
    "voltage_regulation",
    "unbalance",
    "harmonics",
    "reliability",
    "motor_starting",
    "protection_coordination",
    "arc_flash",
    "yearly_energy",
    "microgrid_island",
)  # studies run on their own circuit by studies._phase2
PLANNED: dict[str, int] = {}


class Place(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lonlat: tuple[float, float] | None = None
    label: str | None = None


class Zone(BaseModel):
    model_config = ConfigDict(extra="forbid")
    downstream_of: str


class Target(BaseModel):
    """Exactly one way to say where an edit applies."""

    model_config = ConfigDict(extra="forbid")
    node: str | None = None
    section: str | None = None
    device: str | None = None
    section_ids: list[str] | None = None
    place: Place | None = None
    zone: Zone | None = None
    consumer_class: str | None = None
    feeder: bool | None = None
    level: Literal["auto", "mv", "lv", "any"] = "auto"  # voltage level a place may resolve to

    @model_validator(mode="after")
    def _one(self) -> Target:
        keys = [
            k
            for k in ("node", "section", "device", "section_ids", "place", "zone", "consumer_class", "feeder")
            if getattr(self, k) not in (None, False)
        ]
        if len(keys) != 1:
            raise ValueError(
                f"a target needs exactly one of node, section, device, section_ids, place, zone, "
                f"consumer_class, feeder (got {keys or 'none'})"
            )
        return self

    @property
    def kind(self) -> str:
        for k in ("node", "section", "device", "section_ids", "place", "zone", "consumer_class", "feeder"):
            if getattr(self, k) not in (None, False):
                return k
        return "feeder"


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["fixed_pf", "volt_var", "volt_watt"] = "fixed_pf"
    curve: str | None = None


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal[
        "scale_load",
        "add_load",
        "add_der",
        "add_capacitor",
        "set_switch",
        "replace_conductor",
        "replace_transformer",
        "disable_element",
        "set_source",
        "set_profile",
        "set_control",
        "set_phase",
        "add_protection",
    ]
    target: Target | None = None
    at: Target | None = None
    factor: float | None = Field(default=None, gt=0)
    kind: Literal["pv", "bess", "generator"] | None = None
    kw: float | None = None
    kwh: float | None = Field(default=None, ge=0)
    kva: float | None = Field(default=None, ge=0)
    kvar: float | None = Field(default=None, ge=0)
    pf: float | None = Field(default=None, ge=-1, le=1)
    phases: str | None = Field(default=None, pattern="^[ABC]{1,3}$")
    consumer_class: str | None = None
    control: Control | None = None
    schedule: list[float] | None = None
    switched: dict[str, float] | None = None
    device: str | None = None
    section: str | None = None
    state: Literal["open", "closed"] | None = None
    equipment_id: str | None = None
    profile: str | list[float] | None = None
    params: dict[str, Any] | None = None
    kvll: float | None = None
    pu: float | None = None
    mva_sc3: float | None = None
    mva_sc1: float | None = None
    r1: float | None = None
    x1: float | None = None
    protection: Literal["fuse", "recloser", "breaker", "sectionalizer"] | None = None
    label: str | None = None

    @model_validator(mode="after")
    def _fields(self) -> Edit:
        need: dict[str, tuple[str, ...]] = {
            "scale_load": ("target", "factor"),
            "add_load": ("at", "kva"),
            "add_der": ("kind", "at", "kw"),
            "add_capacitor": ("at", "kvar"),
            "set_switch": ("device", "state"),
            "replace_conductor": ("target", "equipment_id"),
            "replace_transformer": ("device", "equipment_id"),
        }
        missing = [f for f in need.get(self.op, ()) if getattr(self, f) is None]
        if self.op == "set_phase" and not (self.section and self.phases):
            missing.append("section and phases")
        if self.op == "set_profile" and not (self.target and self.profile is not None):
            missing.append("target and profile")
        if self.op == "add_protection" and not self.section:
            missing.append("section")
        if self.op == "set_control" and not (self.device and self.params):
            missing.append("device and params")
        if self.op == "disable_element" and not (self.section or self.device):
            missing.append("section or device")
        if missing:
            raise ValueError(f"{self.op} needs {', '.join(missing)}")
        return self


#: What each operation reads besides ``op`` and ``label``. A field outside this list changes nothing, so it is
#: reported (``resolved[].ignored``) instead of being dropped in silence.
EDIT_FIELDS: dict[str, frozenset[str]] = {
    "scale_load": frozenset({"target", "factor"}),
    "add_load": frozenset({"at", "kva", "pf", "phases", "consumer_class", "profile"}),
    "add_der": frozenset({"at", "kind", "kw", "pf", "phases"}),
    "add_capacitor": frozenset({"at", "kvar", "phases", "switched"}),
    "set_switch": frozenset({"device", "state"}),
    "replace_conductor": frozenset({"target", "equipment_id"}),
    "replace_transformer": frozenset({"device", "equipment_id"}),
    "disable_element": frozenset({"section", "device"}),
    "set_source": frozenset({"pu", "mva_sc3", "mva_sc1", "r1", "x1"}),
    "set_profile": frozenset({"target", "profile"}),
    "set_control": frozenset({"device", "params"}),
    "set_phase": frozenset({"section", "phases"}),
    "add_protection": frozenset({"section", "protection"}),
}
DER_FIELDS: dict[str, frozenset[str]] = {
    "pv": frozenset({"kva", "control"}),
    "bess": frozenset({"kwh", "schedule"}),
    "generator": frozenset(),
}
PV_CURVES = {"ieee1547_default", "ieee1547", "default"}  # the curve the service uses; no other is implemented


def ignored_fields(edit: Edit) -> list[str]:
    """Fields given on an edit that have no effect on it."""
    used = EDIT_FIELDS[edit.op] | (DER_FIELDS.get(edit.kind or "", frozenset()) if edit.op == "add_der" else set())
    out = [k for k in type(edit).model_fields if k not in ("op", "label") and k not in used]
    out = [k for k in out if getattr(edit, k) is not None]
    curve = edit.control.curve if edit.control and "control" in used else None
    if curve and curve.lower() not in PV_CURVES:
        out.append("control.curve")
    return out


#: Numbers of an edit a sweep can step through.
SWEEPABLE = ("factor", "kw", "kwh", "kva", "kvar", "pf", "pu", "mva_sc3", "mva_sc1")
MAX_SWEEP = 30


class Sweep(BaseModel):
    """One field of one edit, solved once for every value."""

    model_config = ConfigDict(extra="forbid")
    edit: int = Field(default=0, ge=0)
    field: str
    values: list[float] = Field(min_length=1, max_length=MAX_SWEEP)


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    edits: list[Edit] = Field(min_length=1)
    load_levels: list[float] | None = None
    sweep: Sweep | None = None

    @model_validator(mode="before")
    @classmethod
    def _swept_field(cls, data: Any) -> Any:
        """The swept field may be left out of its edit: the scenario itself is then solved at the last value."""
        if not isinstance(data, dict) or not isinstance(data.get("sweep"), dict):
            return data
        sweep, edits = data["sweep"], data.get("edits")
        i, name, values = sweep.get("edit", 0), sweep.get("field"), sweep.get("values")
        if not (isinstance(edits, list) and isinstance(i, int) and 0 <= i < len(edits) and values):
            return data
        edit = edits[i]
        if isinstance(edit, dict) and name in SWEEPABLE and edit.get(name) is None:
            return {**data, "edits": [*edits[:i], {**edit, name: values[-1]}, *edits[i + 1 :]]}
        return data

    @model_validator(mode="after")
    def _sweep_fits(self) -> Scenario:
        if self.sweep is None:
            return self
        if self.sweep.edit >= len(self.edits):
            raise ValueError(f"sweep.edit is {self.sweep.edit}, but the scenario has {len(self.edits)} edit(s)")
        edit, name = self.edits[self.sweep.edit], self.sweep.field
        if name not in SWEEPABLE:
            raise ValueError(f"sweep.field is one of {', '.join(SWEEPABLE)} (got {name!r})")
        if name in ignored_fields(edit.model_copy(update={name: self.sweep.values[0]})):
            raise ValueError(f"{edit.op} does not use {name}, so a sweep over it would change nothing")
        for value in self.sweep.values:
            self.at(value)
        return self

    def at(self, value: float) -> Scenario:
        """The scenario with the swept field at ``value``."""
        if self.sweep is None:
            return self
        i = self.sweep.edit
        edit = Edit.model_validate({**self.edits[i].model_dump(exclude_none=True), self.sweep.field: value})
        edits = [*self.edits[:i], edit, *self.edits[i + 1 :]]
        return self.model_copy(update={"edits": edits, "sweep": None})


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vmin_pu: float | None = None
    vmax_pu: float | None = None
    line_loading_max_pct: float | None = None
    transformer_loading_max_pct: float | None = None
    unbalance_max_pct: float | None = None
    fault_margin_min_pct: float | None = None


class StudyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str | None = None
    rerun_of: str | None = None  # the earlier study this one repeats (set by Jobs.rerun)
    network: dict[str, Any] | None = None
    networks: list[dict[str, Any]] | None = None  # several feeders of one substation (core/multifeeder.py)
    substation: dict[str, Any] | None = None
    equipment: list[dict[str, Any]] = Field(default_factory=list)
    study_type: StudyType | None = None
    studies: list[StudyType] | None = None
    scenario: Scenario | None = None
    compare_with: str = "base"
    options: dict[str, Any] = Field(default_factory=dict)
    limits: Limits = Field(default_factory=Limits)
    profiles: dict[str, list[float]] | None = None
    frequency_hz: float | None = None
    seed: int | None = None
    overlays: list[str] | None = None

    @model_validator(mode="after")
    def _shape(self) -> StudyRequest:
        if (self.network is None) == (self.networks is None):
            raise ValueError("give network (one feeder) or networks (several feeders of a substation)")
        if self.scenario is None and self.study_type is None:
            raise ValueError("give study_type, or a scenario with studies")
        if self.scenario is not None and not (self.studies or self.study_type):
            self.studies = ["powerflow"]
        if self.scenario is not None and self.study_type and not self.studies:
            self.studies = [self.study_type]
        return self

    @property
    def feeder_code(self) -> str:
        if self.network is not None:
            return str(self.network.get("feeder_code", "?"))
        return "+".join(str(n.get("feeder_code", "?")) for n in self.networks or [])

    def kinds(self) -> list[str]:
        if self.scenario is not None:
            return list(dict.fromkeys(self.studies or ["powerflow"]))
        return [self.study_type] if self.study_type else []
