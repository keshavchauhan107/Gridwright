"""The voice command catalogue: every example routes to its own command, and the UI actions match the frontend."""

from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from gridwright.agents.service import BUILTIN_PLANNER
from gridwright.voice.actions import (
    AGENT_UI_ACTION_TYPES,
    CAMERA_UI_ACTION_TYPES,
    DRAW_UI_ACTION_TYPES,
    EXISTING_UI_ACTION_TYPES,
    PANELS,
    UI_ACTION_TYPES,
    VIEWS,
    VOICE_UI_ACTION_TYPES,
)
from gridwright.voice.catalogue import CATALOGUE_FILE, PROMPT_MAX_CHARS, builtin_catalogue, parse_catalogue
from gridwright.voice.router import VoiceRouter
from gridwright.voice.slots import (
    PANEL_WORDS,
    PLANNER_MODEL,
    STUDY_TYPES,
    STUDY_WORDS,
    VIEW_WORDS,
    FeederIndex,
    FeederName,
)
from tests.conftest import REPO_ROOT

MODELS_TS = REPO_ROOT / "frontend" / "src" / "app" / "core" / "models.ts"
FEEDERS = FeederIndex.build(
    [
        FeederName("ASHB_11KV_008261", "ASHBROOK 8261"),
        FeederName("ASHB_11KV_008262", "ASHBROOK 8262"),
        FeederName("RVSD-11KV-000001", "FEEDER ONE", ("RVSD-11KV-000001 - FEEDER ONE",)),
    ]
)
# The screen the examples are spoken on: a feeder is open and a study overlay is shown.
SCREEN = {
    "view": "geo",
    "active_feeder": "RVSD-11KV-000001",
    "active_feeder_name": "FEEDER ONE",
    "overlay": {"study_id": "st_1", "name": "voltage"},
    "last_study_id": "st_1",
}
# Commands that need another screen: a zoom percentage is spoken in the Schematic view (C2), "it" with one selected, and
# the camera in a browser that has one.
TRANSFORMER = {"type": "transformer", "id": "RVSD-11KV-000001:DT3"}
SCREEN_FOR = {
    "zoom.percent": {**SCREEN, "view": "schematic"},
    "zoom.selected": {**SCREEN, "selection": [TRANSFORMER]},
    "camera.on": {**SCREEN, "camera": "off"},
    "camera.sketch": {**SCREEN, "camera": "on"},
}
EXAMPLES = [(c.id, example) for c in builtin_catalogue().commands for example in c.examples]
PATTERNS = [(c.id, raw) for c in builtin_catalogue().commands for raw in c.patterns]


@pytest.mark.parametrize(("command_id", "example"), EXAMPLES, ids=[f"{c}:{e}" for c, e in EXAMPLES])
def test_every_example_routes_to_its_command(command_id: str, example: str) -> None:
    decision = VoiceRouter(builtin_catalogue(), FEEDERS).route(example, SCREEN_FOR.get(command_id, SCREEN))
    assert decision.command_id == command_id, decision
    assert decision.tier == 1
    command = builtin_catalogue().get(command_id)
    assert command is not None and decision.kind == command.kind


@pytest.mark.parametrize(("command_id", "pattern"), PATTERNS, ids=[f"{c}:{p}" for c, p in PATTERNS])
def test_every_pattern_has_an_example(command_id: str, pattern: str) -> None:
    """C11: the coverage rule. Every pattern of every command is matched by at least one of its own examples."""
    catalogue = builtin_catalogue()
    command = catalogue.get(command_id)
    assert command is not None
    compiled = command.compiled[command.patterns.index(pattern)]
    assert any(compiled.fullmatch(catalogue.normalise(e)) for e in command.examples), pattern


def test_zoom_to_it_is_the_one_selected_element() -> None:
    router = VoiceRouter(builtin_catalogue(), FEEDERS)
    d = router.route("Zoom to it.", {**SCREEN, "selected": TRANSFORMER})
    assert d.actions == [{"type": "zoom_to_element", "id": "transformer:RVSD-11KV-000001:DT3"}]
    assert d.say == "Zoomed to DT3"
    named = {**SCREEN, "selection": [{**TRANSFORMER, "label": "School road"}]}
    assert router.route("zoom to the selection", named).say == "Zoomed to School road"
    for screen in (SCREEN, {**SCREEN, "selection": [TRANSFORMER, {"type": "breaker", "id": "BRK-1"}]}):
        assert router.route("zoom to it", screen).kind == "chat"  # which one? the agent knows, or asks
    assert router.route("zoom to the feeder", SCREEN_FOR["zoom.selected"]).command_id == "zoom.fit"


def test_v1_coverage() -> None:
    """The commands docs/voice-control.md section 5 promises for V1."""
    ids = {c.id for c in builtin_catalogue().commands}
    assert {
        "view.geo", "view.schematic", "feeder.open", "zoom.in", "zoom.out", "zoom.fit", "panel.open", "panel.close",
        "selection.clear", "overlay.show", "overlay.clear", "route.clear", "control.new_chat", "control.stop",
        "control.cancel", "control.confirm", "control.reject", "control.dictate_on", "control.dictate_off",
        "study.load_flow", "feeder.validate", "edit.undo", "study.run", "study.what_if_load", "control.help",
    } <= ids  # fmt: skip
    controls = {c.control for c in builtin_catalogue().commands if c.kind == "control"}
    assert controls == {
        "stop",
        "cancel",
        "confirm",
        "reject",
        "dictate_on",
        "dictate_off",
        "new_chat",
        "help",
        "speak_on",
        "speak_off",
        "repeat",
    }


def test_catalogue_actions_are_known_ui_actions() -> None:
    catalogue = builtin_catalogue()
    assert catalogue.action_types() <= UI_ACTION_TYPES
    assert set(VOICE_UI_ACTION_TYPES) <= catalogue.action_types()  # every new action has a spoken command
    # the voice agent's actions (V4) have no catalogue command, but for "zoom to it" and "read this sketch"
    agents = (*AGENT_UI_ACTION_TYPES, *DRAW_UI_ACTION_TYPES, *CAMERA_UI_ACTION_TYPES)
    assert set(agents) & catalogue.action_types() == {"zoom_to_element", "read_sketch"}
    total = len(EXISTING_UI_ACTION_TYPES) + len(VOICE_UI_ACTION_TYPES) + len(agents)
    assert len(UI_ACTION_TYPES) == total == 22


def test_ui_action_types_match_the_frontend() -> None:
    """``UiAction.type`` in frontend/src/app/core/models.ts lists exactly UI_ACTION_TYPES."""
    if not MODELS_TS.is_file():
        pytest.skip("frontend sources not present")
    text = MODELS_TS.read_text(encoding="utf-8")
    union = re.search(r"export interface UiAction \{\s*type:\s*([^;]+);", text)
    assert union is not None, "UiAction.type not found in models.ts"
    frontend = set(re.findall(r"'([a-z_]+)'", union.group(1)))
    assert frontend == set(UI_ACTION_TYPES), {
        "only in models.ts": sorted(frontend - UI_ACTION_TYPES),
        "only in UI_ACTION_TYPES": sorted(UI_ACTION_TYPES - frontend),
    }


class TestPrompt:
    """What speech recognition is told to expect."""

    def test_the_names_on_screen_the_terms_and_sentences_as_they_are_said(self) -> None:
        prompt = builtin_catalogue().prompt(["NORTHFIELD VIA LAKESIDE", "2LK1-11KV-081869"])
        assert prompt.startswith(
            "Grid planning terms: NORTHFIELD VIA LAKESIDE, 2LK1-11KV-081869, busbar, feeder, breaker, "
        )
        assert ", substation. Validate the feeder. What if load grows 20 percent? " in prompt
        assert prompt.endswith(" one on each transformer. Put 30 kW of solar on S2.")
        assert len(prompt) <= PROMPT_MAX_CHARS

    def test_long_names_do_not_push_the_sentences_out(self) -> None:
        catalogue = builtin_catalogue()
        prompt = catalogue.prompt([f"SUBSTATION NUMBER {i} VIA A VERY LONG ROAD" for i in range(20)])
        assert prompt.startswith("Grid planning terms: SUBSTATION NUMBER 0 VIA A VERY LONG ROAD, ")
        assert prompt.endswith(f". {' '.join(catalogue.spoken)}") and len(prompt) <= PROMPT_MAX_CHARS

    def test_no_word_in_it_acts_on_its_own(self) -> None:
        """F1: the words of a prompt turn up in the transcripts of short noises."""
        catalogue = builtin_catalogue()
        words = set(catalogue.normalise(catalogue.prompt()).split())
        assert not words & {"yes", "no", "okay", "confirm", "approve", "reject", "cancel", "stop", "undo"}
        router = VoiceRouter(catalogue, FEEDERS)
        for sentence in catalogue.spoken:
            routed = router.route(sentence, SCREEN)
            assert routed.kind != "control" and routed.command_id != "edit.undo", sentence

    def test_kilowatt_hours_are_not_in_it(self) -> None:
        """With "50 kWh" in the prompt, "hang a forty kilowatt load on ..." was written "Hang a 40 kWh on ..."."""
        assert "kwh" not in builtin_catalogue().prompt().lower()

    def test_it_names_no_feeder(self) -> None:
        """C4: speech recognition would hear that feeder's name, or its number, in others."""
        bare = builtin_catalogue().prompt()
        assert not re.search(r"\d{3,}(?! (?:kVA|metres)\b)", bare) and "ashb" not in bare.lower()


def test_help_lists_every_command() -> None:
    entries = [c.help() for c in builtin_catalogue().commands]
    assert all(e["examples"] and e["kind"] in ("ui", "chat", "control", "dictate") for e in entries)
    assert all(e["say"] for e in entries)


def _raw() -> dict[str, Any]:
    return yaml.safe_load(CATALOGUE_FILE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"slots": {"feeder": "nonsense"}}, "unknown slot resolvers"),
        ({"patterns": ["open {thing}"], "slots": {}}, "undeclared slots"),
        ({"actions": [{"type": "launch_rocket"}]}, "unknown UI action types"),
        ({"patterns": ["open (the"]}, "invalid pattern"),
        ({"say": "Opened {panel} {other}"}, "templates use undeclared slots"),
    ],
)
def test_invalid_commands_are_rejected(change: dict[str, Any], message: str) -> None:
    data = _raw()
    command = next(c for c in data["commands"] if c["id"] == "panel.open")
    command.update(change)
    with pytest.raises(ValueError, match=message):
        parse_catalogue(data)


@pytest.mark.parametrize(
    ("command_id", "action", "message"),
    [
        ("view.schematic", {"type": "set_view", "view": "map"}, "set_view.view must be one of"),
        ("zoom.in", {"type": "zoom", "zoom": "closer"}, "zoom.zoom must be one of"),
        ("panel.open", {"type": "open_panel", "panel": "toolbar"}, "open_panel.panel must be one of"),
        ("panel.open", {"type": "open_panel", "panel": "all"}, "open_panel.panel must be one of"),
        (
            "panel.close_all",
            {"type": "close_panel", "panel": "everything"},
            "close_panel.panel must be one of",
        ),
        ("feeder.open", {"type": "focus_feeder", "feeder": "{feeder}", "view": "sld"}, "focus_feeder.view"),
    ],
)
def test_action_values_are_validated_on_load(command_id: str, action: dict[str, Any], message: str) -> None:
    """F8: a typo in an action value fails here, not as a silent no-op after a success toast."""
    data = _raw()
    next(c for c in data["commands"] if c["id"] == command_id)["actions"] = [action]
    with pytest.raises(ValueError, match=message):
        parse_catalogue(data)


def test_valid_action_values_load() -> None:
    data = _raw()
    next(c for c in data["commands"] if c["id"] == "panel.close_all")["actions"] = [
        {"type": "close_panel", "panel": "map_toolbar"}
    ]
    next(c for c in data["commands"] if c["id"] == "zoom.in")["actions"] = [{"type": "zoom", "zoom": "fit"}]
    parse_catalogue(data)  # literal values from the lists and "{slot}" placeholders are fine


def test_resolver_values_are_known_action_values() -> None:
    assert set(PANEL_WORDS.values()) <= set(PANELS)
    assert set(VIEW_WORDS.values()) <= set(VIEWS)
    assert set(STUDY_WORDS.values()) == set(STUDY_TYPES)


def test_study_types_are_grid_study_ids() -> None:
    """C6: the study_type resolver returns Gridwright Study ids; the planner model is the one the agents know."""
    assert PLANNER_MODEL == BUILTIN_PLANNER
    model_py = REPO_ROOT / "gridwright-study" / "src" / "gridwright_study" / "model.py"
    if not model_py.is_file():
        pytest.skip("gridwright-study sources not present")
    literal = re.search(r"StudyType = Literal\[(.*?)\]", model_py.read_text(encoding="utf-8"), re.S)
    assert literal is not None
    ids = set(re.findall(r'"([a-z0-9_]+)"', literal.group(1)))
    assert set(STUDY_TYPES) <= ids and ids - set(STUDY_TYPES) == {
        "powerflow"
    }  # power flow is study.load_flow


def test_model_templates_are_checked() -> None:
    data = _raw()
    next(c for c in data["commands"] if c["id"] == "study.run")["model"] = "{feeder_model}"
    with pytest.raises(ValueError, match="templates use undeclared slots"):
        parse_catalogue(data)


def test_duplicate_ids_and_controls_are_rejected() -> None:
    data = _raw()
    data["commands"].append(dict(data["commands"][0]))
    with pytest.raises(ValueError, match="duplicate command ids"):
        parse_catalogue(data)
    data = _raw()
    next(c for c in data["commands"] if c["kind"] == "control")["control"] = "launch"
    with pytest.raises(ValueError, match="control must be one of"):
        parse_catalogue(data)
    data = _raw()
    next(c for c in data["commands"] if c["kind"] == "chat").pop("chat")
    with pytest.raises(ValueError, match="needs the chat text"):
        parse_catalogue(data)
