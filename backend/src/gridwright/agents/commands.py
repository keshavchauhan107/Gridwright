"""Slash commands: ``/name args`` in the chat runs one tool directly, without an AI model (instant, deterministic).

The registry is the single list the chat box menu (``GET /api/v1/chat/commands``), ``/help`` and the agent's prompt
are built from. A command either rewrites itself into a sentence the built-in planner already answers
(``/validate X`` -> "validate X") or names a tool and its arguments (``/pv 1MW Meadow View`` -> ``what_if``).

Arguments: positional words, ``key=value`` pairs (``feeder=``, ``node=``, ``hours=`` ...; numbers become numbers),
sizes like ``500kW`` / ``1 MW`` / ``20%``. The feeder is the one on screen unless ``feeder=`` is given.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

Plan = tuple[str, dict[str, Any]] | str  # (tool, arguments) or a sentence for the built-in planner


class CommandError(ValueError):
    """Bad arguments: the message is shown with the command's usage."""


@dataclass
class Args:
    words: list[str] = field(default_factory=list)  # positional, in order
    kv: dict[str, Any] = field(default_factory=dict)
    raw: str = ""  # everything after the command name

    @property
    def text(self) -> str:
        return " ".join(self.words).strip()

    def feeder(self) -> dict[str, Any]:
        return {"feeder": str(self.kv.pop("feeder"))} if "feeder" in self.kv else {}

    def size_kw(self, required: bool = True) -> float | None:
        """First size in the words (``1MW``, ``500 kW``, ``2.5mw``, ``200hp``), removed from them."""
        joined = " ".join(self.words)
        m = re.search(r"(\d+(?:\.\d+)?)\s*(mw|kw|hp)\b", joined, re.IGNORECASE)
        if not m:
            if required:
                raise CommandError("give a size, e.g. 500kW or 1MW")
            return None
        self.words = (joined[: m.start()] + joined[m.end() :]).split()
        return float(m.group(1)) * {"mw": 1000.0, "kw": 1.0, "hp": 0.746}[m.group(2).lower()]

    def percent(self) -> float | None:
        joined = " ".join(self.words)
        m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", joined)
        if not m:
            return None
        self.words = (joined[: m.start()] + joined[m.end() :]).split()
        return float(m.group(1))

    def place_or_node(self) -> dict[str, Any]:
        """``node=N47`` or the remaining words as a place name (leading at / near / in dropped)."""
        if "node" in self.kv:
            return {"node": str(self.kv.pop("node"))}
        words = [w for w in self.words if w.lower() not in ("at", "near", "in", "on", "the")]
        if not words:
            raise CommandError("say where: a place name or node=<id>")
        return {"place": {"label": " ".join(words)}}

    def options(self, *keys: str) -> dict[str, Any]:
        return {k: self.kv.pop(k) for k in keys if k in self.kv}


@dataclass(frozen=True)
class Command:
    name: str
    usage: str
    summary: str
    category: str
    example: str
    build: Callable[[Args], Plan]
    aliases: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "usage": self.usage,
            "summary": self.summary,
            "category": self.category,
            "example": self.example,
            "aliases": list(self.aliases),
        }


def _num(value: str) -> Any:
    low = value.lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    try:
        return int(value) if re.fullmatch(r"[+-]?\d+", value) else float(value)
    except ValueError:
        return value


def parse(text: str) -> tuple[str, Args]:
    """``/name a b k=v`` -> (name, Args)."""
    body = text.strip()[1:]
    name, _, rest = body.partition(" ")
    try:
        tokens = shlex.split(rest)
    except ValueError:
        tokens = rest.split()
    args = Args(raw=rest.strip())
    for tok in tokens:
        if "=" in tok and re.match(r"^[a-z_]+=", tok):
            k, v = tok.split("=", 1)
            args.kv[k] = _num(v)
        else:
            args.words.append(tok)
    return name.lower(), args


# ------------------------------------------------------------------ builders
def _study(
    kind: str, *option_keys: str, extra: Callable[[Args], dict[str, Any]] | None = None
) -> Callable[[Args], Plan]:
    def build(a: Args) -> Plan:
        args: dict[str, Any] = {"study_type": kind, **a.feeder()}
        if "substation" in a.kv:
            args["substation"] = str(a.kv.pop("substation"))
        opts = a.options(*option_keys)
        if extra:
            opts.update(extra(a))
        opts.update(a.kv)  # any other key=value goes to the study's options
        if opts:
            args["options"] = opts
        return "run_study", args

    return build


def _what_if(name: str, edits: list[dict[str, Any]], a: Args, studies: list[str] | None = None) -> Plan:
    args: dict[str, Any] = {"scenario": {"name": name, "edits": edits}, **a.feeder()}
    if studies:
        args["studies"] = studies
    return "what_if", args


def _pv(a: Args) -> Plan:
    kw = a.size_kw()
    at = a.place_or_node()
    where = at.get("node") or at["place"]["label"]
    edit: dict[str, Any] = {"op": "add_der", "kind": "pv", "kw": kw, "at": at}
    if a.kv.pop("voltvar", False):
        edit["control"] = {"mode": "volt_var"}
    return _what_if(f"{kw:g} kW PV at {where}", [edit], a, _also(a, "der_impact"))


def _battery(a: Args) -> Plan:
    kw = a.size_kw()
    kwh = a.kv.pop("kwh", None)
    if kwh is None and re.search(r"\d+\s*kwh", " ".join(a.words), re.I):
        m = re.search(r"(\d+(?:\.\d+)?)\s*kwh", " ".join(a.words), re.I)
        kwh = float(m.group(1)) if m else None
        a.words = re.sub(r"\d+(?:\.\d+)?\s*kwh", "", " ".join(a.words), flags=re.I).split()
    at = a.place_or_node()
    where = at.get("node") or at["place"]["label"]
    edit: dict[str, Any] = {"op": "add_der", "kind": "bess", "kw": kw, "at": at}
    if kwh:
        edit["kwh"] = float(kwh)
    return _what_if(f"{kw:g} kW battery at {where}", [edit], a, _also(a, "der_impact"))


def _generator(a: Args) -> Plan:
    kw = a.size_kw()
    at = a.place_or_node()
    where = at.get("node") or at["place"]["label"]
    return _what_if(
        f"{kw:g} kW generator at {where}",
        [{"op": "add_der", "kind": "generator", "kw": kw, "at": at}],
        a,
        _also(a, "der_impact"),
    )


EV_SHAPES = {
    "home": "ev_home",
    "work": "ev_workplace",
    "workplace": "ev_workplace",
    "depot": "ev_depot",
    "public": "ev_public",
    "fast": "ev_public",
}


def _ev(a: Args) -> Plan:
    count = re.search(r"(\d+)\s*x\s*(\d+(?:\.\d+)?)\s*kw", " ".join(a.words), re.I)  # 50x7kW
    if count:
        kw = float(count.group(1)) * float(count.group(2))
        a.words = " ".join(a.words).replace(count.group(0), "").split()
    else:
        kw = a.size_kw() or 0.0
    shape = "ev_home"
    for w in list(a.words):
        if w.lower() in EV_SHAPES:
            shape = EV_SHAPES[w.lower()]
            a.words.remove(w)
    shape = str(a.kv.pop("profile", shape))
    at = a.place_or_node()
    where = at.get("node") or at["place"]["label"]
    edit = {
        "op": "add_load",
        "at": at,
        "kva": round(kw / 0.95, 1),
        "pf": 0.95,
        "consumer_class": "EV",
        "profile": shape,
    }
    return _what_if(f"{kw:g} kW EV charging at {where}", [edit], a, _also(a, "powerflow", "losses_energy"))


def _load(a: Args) -> Plan:
    pct = a.percent()
    if pct is None:
        factor = a.kv.pop("factor", None)
        if factor is None:
            raise CommandError("give the change, e.g. +20% or factor=1.2")
        pct = (float(factor) - 1) * 100
    factor = round(1 + pct / 100, 4)
    return _what_if(
        f"Load {pct:+g} %",
        [{"op": "scale_load", "target": {"feeder": True}, "factor": factor}],
        a,
        _also(a, "powerflow"),
    )


def _also(a: Args, *base: str) -> list[str] | None:
    """``with=protection_adequacy,harmonics`` adds studies on the changed network."""
    extra = [s.strip() for s in str(a.kv.pop("with", "")).split(",") if s.strip()]
    extra = [ALIAS_STUDY.get(s, s) for s in extra]
    return [*base, *[s for s in extra if s not in base]] if extra else (list(base) if len(base) > 1 else None)


def _motor(a: Args) -> Plan:
    kw = a.size_kw()
    opts: dict[str, Any] = {"kw": kw, **a.options("starter", "starts_per_hour", "load_type")}
    opts.update(a.place_or_node())
    args: dict[str, Any] = {"study_type": "motor_starting", "options": {**opts, **a.kv}, **a.feeder()}
    return "run_study", args


def _island(a: Args) -> Plan:
    if not a.words and "boundary" not in a.kv:
        raise CommandError("give the switch or section the island starts at")
    opts: dict[str, Any] = {"boundary": str(a.kv.pop("boundary", a.words[0] if a.words else ""))}
    hours = a.kv.pop("hours", None)
    m = re.search(r"(\d+)\s*h", " ".join(a.words[1:]))
    if hours or m:
        opts["duration_h"] = int(hours or (m.group(1) if m else 24))
    return "run_study", {"study_type": "microgrid_island", "options": {**opts, **a.kv}, **a.feeder()}


def _substation(a: Args) -> Plan:
    if not a.words:
        raise CommandError("give the substation code or name")
    study = "powerflow"
    if a.words[-1].lower() in ALIAS_STUDY or a.words[-1].lower() in STUDY_TYPES:
        study = ALIAS_STUDY.get(a.words[-1].lower(), a.words[-1].lower())
        a.words = a.words[:-1]
    return "run_study", {
        "study_type": study,
        "substation": " ".join(a.words),
        **({"options": a.kv} if a.kv else {}),
    }


def _generic_study(a: Args) -> Plan:
    if not a.words:
        raise CommandError(f"name the study: {', '.join(STUDY_TYPES)}")
    kind = ALIAS_STUDY.get(a.words[0].lower(), a.words[0].lower())
    if kind not in STUDY_TYPES:
        raise CommandError(f"unknown study {a.words[0]!r}; one of {', '.join(STUDY_TYPES)}")
    a.words = a.words[1:]
    return _study(kind)(a)


def _need_id(a: Args, what: str = "study id") -> str:
    if not a.words:
        raise CommandError(f"give the {what} (st_...)")
    return a.words[0]


def _overlay(a: Args) -> tuple[str, dict[str, Any]]:
    study = _need_id(a)
    in_3d = [w for w in a.words[1:] if w.lower() == "3d"]
    names = [w for w in a.words[1:] if w.lower() != "3d"]
    return "show_study_overlay", {
        "study_id": study,
        **({"overlay": names[0]} if names else {}),
        **({"view": "3d"} if in_3d else {}),
    }


STUDY_TYPES = (
    "powerflow",
    "load_growth",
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
    "protection_coordination",
    "arc_flash",
    "motor_starting",
    "yearly_energy",
    "microgrid_island",
)
ALIAS_STUDY = {
    "pf": "powerflow",
    "growth": "load_growth",
    "protection": "protection_adequacy",
    "capacitors": "capacitor_placement",
    "hosting": "hosting_capacity",
    "bess": "bess_siting",
    "losses": "losses_energy",
    "n1": "contingency_n1",
    "n-1": "contingency_n1",
    "cvr": "voltage_regulation",
    "regulation": "voltage_regulation",
    "coordination": "protection_coordination",
    "tcc": "protection_coordination",
    "arcflash": "arc_flash",
    "motor": "motor_starting",
    "yearly": "yearly_energy",
    "island": "microgrid_island",
    "thd": "harmonics",
}


def _usage(a: Args) -> Plan:
    from gridwright.llm.usage import PERIODS

    word = a.text.lower() or "7d"
    period = {"day": "today", "week": "7d", "month": "30d"}.get(word, word)
    if period not in PERIODS:
        raise CommandError(f"the period is one of {', '.join(PERIODS)}")
    return "info", {"topic": "usage", "words": [period]}


C = Command
COMMANDS: list[Command] = [
    # about the system (answers from live data, no study)
    C(
        "features",
        "/features",
        "What the system can do, with something to try for each",
        "About",
        "/features",
        lambda a: ("info", {"topic": "features"}),
        (),
    ),
    C(
        "status",
        "/status [study id]",
        "Health of every module (database, OpenDSS service, SLD vision, AI models); with a study id: that study",
        "About",
        "/status",
        lambda a: (
            ("study_status", {"study_id": a.words[0]})
            if a.words and a.words[0].startswith("st_")
            else ("info", {"topic": "status"})
        ),
        ("modules", "doctor", "health"),
    ),
    C(
        "studies",
        "/studies",
        "Every OpenDSS study type and the command that runs it",
        "About",
        "/studies",
        lambda a: ("info", {"topic": "studies"}),
    ),
    C(
        "scenarios",
        "/scenarios",
        "What-if operations and which can be applied to the network",
        "About",
        "/scenarios",
        lambda a: ("info", {"topic": "scenarios"}),
        ("ops",),
    ),
    C(
        "overlays",
        "/overlays",
        "Map overlays and their colours",
        "About",
        "/overlays",
        lambda a: ("info", {"topic": "overlays"}),
    ),
    C(
        "rules",
        "/rules",
        "Rule book version and the study finding ids",
        "About",
        "/rules",
        lambda a: ("info", {"topic": "rules"}),
    ),
    C(
        "tools",
        "/tools",
        "The tools the agents can call",
        "About",
        "/tools",
        lambda a: ("info", {"topic": "tools"}),
    ),
    C(
        "agents",
        "/agents",
        "The supervisor and its specialists",
        "About",
        "/agents",
        lambda a: ("info", {"topic": "agents"}),
    ),
    C(
        "model",
        "/model",
        "Which AI models answer, and how to pick one",
        "About",
        "/model",
        lambda a: ("info", {"topic": "model"}),
        ("models",),
    ),
    C(
        "usage",
        "/usage [today | 7d | 30d | all]",
        "AI metrics, live: calls, tokens, speed, failures, models, tools, and each call's prompt and reply",
        "About",
        "/usage today",
        _usage,
        ("metrics",),
    ),
    C(
        "context",
        "/context",
        "What I am working with: feeder, latest study, open recommendations",
        "About",
        "/context",
        lambda a: ("info", {"topic": "context"}),
    ),
    C(
        "memory",
        "/memory",
        "Long-term memories (add one with: remember that ...)",
        "About",
        "/memory",
        lambda a: ("info", {"topic": "memory"}),
    ),
    C(
        "examples",
        "/examples [topic]",
        "Example questions by topic",
        "About",
        "/examples protection",
        lambda a: ("info", {"topic": "examples", "words": a.words}),
    ),
    C(
        "shortcuts",
        "/shortcuts",
        "Keyboard shortcuts of the chat",
        "About",
        "/shortcuts",
        lambda a: ("info", {"topic": "shortcuts"}),
        ("keys",),
    ),
    C(
        "version",
        "/version",
        "Versions of the app, rule book, study service and OpenDSS",
        "About",
        "/version",
        lambda a: ("info", {"topic": "version"}),
    ),
    C("new", "/new", "Start a new chat", "About", "/new", lambda a: ("info", {"topic": "new"})),
    # general
    C(
        "help",
        "/help [command]",
        "List the commands, or explain one",
        "General",
        "/help pv",
        lambda a: "help",
    ),
    C(
        "feeders",
        "/feeders [substation]",
        "List feeders, optionally of a substation",
        "General",
        "/feeders RIVERSIDE",
        lambda a: f"list feeders of {a.text}" if a.text else "list feeders",
    ),
    C(
        "open",
        "/open <feeder>",
        "Show a feeder on the map with its summary",
        "General",
        "/open RVSD-11KV-013272",
        lambda a: f"show feeder {a.text or a.kv.get('feeder', '')}".strip(),
    ),
    C(
        "validate",
        "/validate [feeder]",
        "Run the validation rules on a feeder",
        "General",
        "/validate",
        lambda a: f"validate {a.text or a.kv.get('feeder', '')}".strip(),
    ),
    C(
        "fix",
        "/fix [feeder]",
        "Apply the automatic fixes and validate again",
        "General",
        "/fix",
        lambda a: f"fix {a.text or a.kv.get('feeder', '')}".strip(),
    ),
    C(
        "loadflow",
        "/loadflow [feeder]",
        "The platform's quick load flow (voltage drop, losses)",
        "General",
        "/loadflow",
        lambda a: f"load flow {a.text or a.kv.get('feeder', '')}".strip(),
    ),
    C(
        "clearances",
        "/clearances [feeder]",
        "Distance of the conductors to the ground, streets and buildings, in the 3D view",
        "General",
        "/clearances",
        lambda a: f"check clearances {a.text or a.kv.get('feeder', '')}".strip(),
    ),
    C(
        "undo",
        "/undo [feeder]",
        "Undo the last change to a feeder",
        "General",
        "/undo",
        lambda a: f"undo {a.text or a.kv.get('feeder', '')}".strip(),
    ),
    # OpenDSS studies
    C(
        "powerflow",
        "/powerflow [levels=1,0.1]",
        "OpenDSS power flow: limits, worst points, losses",
        "Studies",
        "/powerflow",
        _study("powerflow"),
        ("pf",),
    ),
    C(
        "growth",
        "/growth [factors=...]",
        "How far load can grow before limits bind",
        "Studies",
        "/growth",
        _study("load_growth"),
    ),
    C(
        "protection",
        "/protection",
        "Fault duty and reach of breakers, fuses, reclosers",
        "Studies",
        "/protection",
        _study("protection_adequacy"),
    ),
    C(
        "coordination",
        "/coordination",
        "Time-current coordination of series protective devices (TCC)",
        "Studies",
        "/coordination",
        _study("protection_coordination"),
        ("tcc",),
    ),
    C(
        "arcflash",
        "/arcflash",
        "Arc-flash incident energy and PPE category (IEEE 1584)",
        "Studies",
        "/arcflash",
        _study("arc_flash"),
    ),
    C(
        "capacitors",
        "/capacitors [max_banks=3]",
        "Best capacitor bank locations and sizes",
        "Studies",
        "/capacitors max_banks=2",
        _study("capacitor_placement"),
    ),
    C(
        "hosting",
        "/hosting [node=N47]",
        "How much PV each node can take",
        "Studies",
        "/hosting",
        _study(
            "hosting_capacity", extra=lambda a: {"nodes": [str(a.kv.pop("node"))]} if "node" in a.kv else {}
        ),
    ),
    C(
        "bess",
        "/bess [target=15]",
        "Battery sites, containers and schedule for peak shaving",
        "Studies",
        "/bess target=15",
        _study(
            "bess_siting",
            extra=lambda a: {"target_peak_reduction_pct": a.kv.pop("target")} if "target" in a.kv else {},
        ),
    ),
    C(
        "losses",
        "/losses",
        "Energy losses over a day and where",
        "Studies",
        "/losses",
        _study("losses_energy"),
    ),
    C(
        "yearly",
        "/yearly [climate=india]",
        "A year of energy, losses, hours outside limits",
        "Studies",
        "/yearly",
        _study("yearly_energy"),
    ),
    C(
        "n1",
        "/n1 [section]",
        "N-1 outages and restoration through ties",
        "Studies",
        "/n1 HTC-2192",
        _study("contingency_n1", extra=lambda a: {"elements": list(a.words)} if a.words else {}),
        ("n-1",),
    ),
    C(
        "cvr",
        "/cvr",
        "Regulators, capacitor switching and conservation voltage reduction",
        "Studies",
        "/cvr",
        _study("voltage_regulation"),
    ),
    C(
        "unbalance",
        "/unbalance",
        "Phase unbalance and laterals to move",
        "Studies",
        "/unbalance",
        _study("unbalance"),
    ),
    C(
        "harmonics",
        "/harmonics",
        "Voltage THD (IEEE 519) and capacitor resonance",
        "Studies",
        "/harmonics",
        _study("harmonics"),
        ("thd",),
    ),
    C(
        "reliability",
        "/reliability [fuse_saving=false]",
        "SAIFI, SAIDI, MAIFI, ENS and where to add fuses",
        "Studies",
        "/reliability",
        _study("reliability"),
    ),
    C(
        "motor",
        "/motor <size> <place | node=>",
        "Voltage dip when a motor starts, starter needed",
        "Studies",
        "/motor 200kW pump house",
        _motor,
    ),
    C(
        "island",
        "/island <switch|section> [hours=4]",
        "Can the area below run as a microgrid",
        "Studies",
        "/island SW-12 hours=4",
        _island,
    ),
    C(
        "study",
        "/study <type> [key=value ...]",
        "Any study type with options",
        "Studies",
        "/study hosting_capacity max_nodes=40",
        _generic_study,
    ),
    # what-if
    C(
        "pv",
        "/pv <size> <place | node=> [with=protection]",
        "What if PV is added here",
        "What-if",
        "/pv 1MW Meadow View",
        _pv,
        ("solar",),
    ),
    C(
        "battery",
        "/battery <kW> [kWh] <place | node=>",
        "What if a battery is added here",
        "What-if",
        "/battery 500kW 1000kWh Meadow View",
        _battery,
    ),
    C(
        "generator",
        "/generator <size> <place | node=>",
        "What if a generator runs here",
        "What-if",
        "/generator 1MW hospital",
        _generator,
    ),
    C(
        "ev",
        "/ev <size | 50x7kW> <place> [home|work|depot|public]",
        "What if EV chargers are added (daily shape)",
        "What-if",
        "/ev 50x7kW Meadow View",
        _ev,
    ),
    C(
        "load",
        "/load <+N%> [with=capacitors]",
        "What if the load grows or falls",
        "What-if",
        "/load +20%",
        _load,
    ),
    C(
        "whatif",
        "/whatif <question>",
        "Any what-if in words (the planner reads it)",
        "What-if",
        "/whatif add 1 MW PV at Meadow View and check the breakers",
        lambda a: a.raw,
    ),
    C(
        "substation",
        "/substation <name> [study]",
        "Study all feeders of a substation together",
        "What-if",
        "/substation Ashbourne n1",
        _substation,
    ),
    # results
    C(
        "overlay",
        "/overlay <study id> [overlay] [3d]",
        "Colour the map, or the 3D view, with a study's overlay",
        "Results",
        "/overlay st_2026... loading",
        _overlay,
    ),
    C(
        "clear",
        "/clear",
        "Remove the study colours from the map",
        "Results",
        "/clear",
        lambda a: ("clear_overlay", {}),
    ),
    C(
        "compare",
        "/compare <study id> <study id> ...",
        "Compare studies side by side",
        "Results",
        "/compare st_a st_b",
        lambda a: ("compare_studies", {"study_ids": a.words[:6]}),
    ),
    C(
        "apply",
        "/apply <study id> [n]",
        "Apply recommendation n of a study (asks for approval)",
        "Results",
        "/apply st_2026... 1",
        lambda a: (
            "apply_study_recommendation",
            {"study_id": _need_id(a), "index": int(a.words[1]) - 1 if len(a.words) > 1 else 0},
        ),
    ),
]
BY_NAME: dict[str, Command] = {}
for _c in COMMANDS:
    BY_NAME[_c.name] = _c
    for _alias in _c.aliases:
        BY_NAME[_alias] = _c


def plan(text: str) -> tuple[Command | None, Plan | None, str | None]:
    """(command, plan, error) for a ``/...`` message."""
    name, args = parse(text)
    cmd = BY_NAME.get(name)
    if cmd is None:
        close = [c.name for c in COMMANDS if c.name.startswith(name[:2])] if name else []
        hint = f" Did you mean {', '.join('/' + c for c in close[:3])}?" if close else ""
        return None, None, f"Unknown command /{name}.{hint} Type /help for the list."
    try:
        return cmd, cmd.build(args), None
    except CommandError as exc:
        return cmd, None, f"/{cmd.name}: {exc}. Usage: `{cmd.usage}` - e.g. `{cmd.example}`"


def help_text(name: str | None = None) -> str:
    if name:
        cmd = BY_NAME.get(name.lstrip("/").lower())
        if cmd is None:
            return f"No command /{name}. Type /help for the list."
        return f"**/{cmd.name}** - {cmd.summary}\n\nUsage: `{cmd.usage}`\n\nExample: `{cmd.example}`"
    lines = [
        "Commands run straight away, without the AI model. The feeder is the one on screen unless you add "
        "`feeder=<code>`; `key=value` sets study options.",
        "",
    ]
    for cat in dict.fromkeys(c.category for c in COMMANDS):
        lines.append(f"**{cat}**")
        lines += [f"- `{c.usage}` - {c.summary}" for c in COMMANDS if c.category == cat]
        lines.append("")
    return "\n".join(lines).strip()


def prompt_summary() -> str:
    """One line for the agent's system prompt."""
    return (
        "The user can also type slash commands (handled before you, without the model): "
        + ", ".join(f"/{c.name}" for c in COMMANDS)
        + ". Mention /help when they ask what you can do."
    )
