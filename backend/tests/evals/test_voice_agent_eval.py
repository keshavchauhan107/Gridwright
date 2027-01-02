"""The voice agent on a set of spoken commands, against the configured voice models (docs/voice-agent.md section 14).

Live only: ``GRIDWRIGHT_EVAL_VOICE_LIVE=1`` runs every item of a set with the real gateway and voice settings
(backend/.env: models, key, free-only, ``voice_agent`` mode), paced under the free per-minute limit.
``GRIDWRIGHT_EVAL_VOICE_SET``:

* ``control`` (default): the tuning set for the app's views and panels. The prompt is tuned on it and shows some of its sentences, so its score is a
  regression check, not an accuracy. Asserted (also for ``draw``, ``ask`` and ``camera``): exact >= 95 %.
* ``holdout``: phrasings the prompt never shows (a test checks it). Measured and reported, never tuned on.
* ``draw`` and ``draw_holdout``: the same two kinds of set for drawing by voice. Each sentence is said in a small
  workspace of its own (tests/fixtures/drawing.py), and what it did to the feeder, the diagram and the screen, or what
  the app asks, is compared with what the item's reference calls do in an identical one (``Drawing``).
* ``ask`` and ``ask_holdout``: questions, and requests that depend on what is there, on a larger feeder. An answer has to name
  what the item lists; where only a picture can tell, the model has to ask for one.
* ``camera`` and ``camera_holdout``: the same feeder, in a browser that has a camera. What it shows is a drawn picture
  (pictures.py); the decision that follows from it is compared.
* ``talk`` and ``talk_holdout``: what is asked of the app's own voice, and small talk.

``GRIDWRIGHT_EVAL_VOICE_ONLY=<pattern>`` runs only the sentences that match it.

Without audio, each sentence goes through ``VoiceRuntime.decide`` as a transcript. ``GRIDWRIGHT_EVAL_VOICE_AUDIO=<dir>``
runs the stream's pipeline instead: ``item_NN.wav`` is heard at speech_end, a view change counts as applied at once, and
the transcript (``item_NN.txt``, Whisper's own text, else the sentence) then confirms, corrects or decides, with the answer
on the audio at hand (live an edit waits for it, LISTENED_S at most). ``exact`` is
what the user ends up with, a wrong move that was corrected afterwards counts as a miss (``corrected``).
``GRIDWRIGHT_EVAL_VOICE_REPLAY=<report>`` takes the models' answers from an earlier report on the same clips, those on the
words only where the transcript is still the same, so that a change of the app's own code costs hardly a request (not after
a change of the prompt or the tools). The report is printed (pytest -s) and written to backend/var/voice-eval.json.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import re
import statistics
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from gridwright.config import BACKEND_DIR, Settings
from gridwright.domain.hierarchy import Hierarchy
from gridwright.formats.nahb import NahbDocument
from gridwright.importers.cyme import CymeImportResult
from gridwright.llm.gateway import LLMGateway, LLMResponse, ToolCall
from gridwright.services.container import Services, build_services
from gridwright.sld.render import bar_directions
from gridwright.store.memory import MemoryStore
from gridwright.voice.catalogue import builtin_catalogue
from gridwright.voice.context import parse_context
from gridwright.voice.drawing.draft import Draft
from gridwright.voice.drawing.wording import as_said
from gridwright.voice.early import beyond, view_only
from gridwright.voice.models import VoiceDecision
from gridwright.voice.prompt import CAMERA_LOOK_PROMPT, CAMERA_PROMPT, LOOK_PROMPT, SYSTEM_PROMPT
from gridwright.voice.runtime import Session, VoiceRuntime
from gridwright.voice.slots import FeederIndex, letters, names_in
from gridwright.voice.tools import LOOK, TOOLS, with_camera
from tests.evals.pictures import picture
from tests.fixtures import drawing as fx
from tests.unit.test_voice_agent import calls, runtime_for
from tests.unit.test_voice_camera import STATIONS
from tests.unit.test_voice_drawing_session import CODE, OTHER, Talk, drawn_on

SET_NAME = os.environ.get("GRIDWRIGHT_EVAL_VOICE_SET", "control")
LIVE = os.environ.get("GRIDWRIGHT_EVAL_VOICE_LIVE") == "1"
AUDIO_DIR = os.environ.get("GRIDWRIGHT_EVAL_VOICE_AUDIO")
REPLAY = os.environ.get("GRIDWRIGHT_EVAL_VOICE_REPLAY")
ONLY = re.compile(os.environ.get("GRIDWRIGHT_EVAL_VOICE_ONLY", ""))
PACE_S = 3.6  # per request: under OpenRouter's 20 a minute for free models
FEEDERS = {
    "drawing": fx.feeder,
    "town": fx.town,
}  # what a set's sentences are said on, where they change or ask about it


def load(name: str) -> dict[str, Any]:
    text = Path(__file__).with_name(f"voice_{name}_set.json").read_text(encoding="utf-8")
    return dict(json.loads(text))


class Recording:
    """The gateway, counting its calls and keeping each reply's raw tool calls for the report."""

    def __init__(self, gateway: LLMGateway) -> None:
        self.gateway = gateway
        self.calls: list[Any] = []
        self.requests = 0
        self.answered: list[Any] = []  # what an earlier run got for this sentence: role and calls, in order

    def __getattr__(self, name: str) -> Any:
        return getattr(self.gateway, name)

    @property
    def tries(self) -> int:
        """What went out under the free limit, with the requests a provider refused and another model then answered."""
        return sum(int(s.get("free_today") or 0) for s in self.gateway.key_stats())

    async def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        on_audio = any(p["type"] == "input_audio" for p in messages[1]["content"])
        role = kwargs["role"] if kwargs.get("role") == "voice_look" else "voice" if on_audio else "voice_text"
        old = next((a for a in self.answered if a[0] == role), None)
        if old is not None:
            self.answered.remove(old)
            reply = LLMResponse("", [ToolCall(name, name, args) for name, args in old[1]])
        else:
            reply = await self.gateway.chat(messages, **kwargs)
            self.requests += 1
        self.calls.append([kwargs.get("role"), [[c.name, c.arguments] for c in reply.tool_calls]])
        return reply


def earlier() -> dict[str, dict[str, Any]]:
    """The rows of the report to replay, by sentence."""
    report = json.loads(Path(REPLAY).read_text(encoding="utf-8")) if REPLAY else {"rows": []}
    return {row["said"]: row for row in report["rows"]}


def after(actions: list[Any], applied: VoiceDecision | None, screen: dict[str, Any]) -> list[Any]:
    """The actions that lead to the same end for a browser that has carried out ``applied`` before."""
    if applied is None:
        return actions
    wanted = beyond(
        VoiceDecision(kind="ui" if actions else "none", tier=4, actions=actions),
        applied,
        parse_context(screen),
    )
    return actions if wanted.applied else wanted.actions


def matches(
    decision: VoiceDecision | None,
    item: dict[str, Any],
    applied: VoiceDecision | None = None,
    screen: dict[str, Any] | None = None,
) -> bool:
    def one(expected: dict[str, Any]) -> bool:
        assert decision is not None
        actions = after(expected.get("actions", []), applied, screen or {})
        if decision.kind != ("ui" if actions and not expected.get("kind") else expected.get("kind", "ui")):
            return False
        if "actions" in expected and decision.actions != actions:
            return False
        if "control" in expected and decision.control != expected["control"]:
            return False
        if expected.get("is_answer") and not decision.is_answer:
            return False
        return not (expected.get("say_contains") and expected["say_contains"] not in (decision.say or ""))

    return decision is not None and any(one(e) for e in item["expect"])


def done(decision: VoiceDecision | None) -> Any:
    return None if decision is None else decision.actions or decision.say or decision.chat_text


@dataclass
class Case:
    """One sentence about to be said: where, and how to tell whether what came of it was meant."""

    rt: VoiceRuntime
    screen: dict[str, Any]
    session: Session
    # the decision, what went before, and what a picture was taken of
    judge: Callable[[VoiceDecision | None, VoiceDecision | None, str | None], Awaitable[bool]]


class Drawing:
    """Items of the sets that are said on a feeder: a fresh workspace each, with the item's ``before`` calls carried out."""

    def __init__(self, settings: Settings, hierarchy: Hierarchy, data: dict[str, Any]) -> None:
        self.settings, self.hierarchy, self.base = settings, hierarchy, data["screen"]
        self.feeder = FEEDERS[data["feeder"]]

    async def _workspace(self, item: dict[str, Any]) -> tuple[Talk, dict[str, Any]]:
        document = NahbDocument(hierarchy=self.hierarchy.model_copy(deep=True))
        services = build_services(self.settings.model_copy(), MemoryStore(document=document))
        await drawn_on(services.store, self.feeder)
        talk = Talk(
            services, mode="llm_first"
        )  # the calls below are carried out, whatever the catalogue knows
        talk.llm.sees, talk.rt.substations = True, FeederIndex.build(STATIONS)
        for name, args in item.get("before", []):
            await talk.say("before this", (name, args))
        screen = {**self.base, **item.get("screen", {})}
        if "before" in item:
            screen["selection"] = talk.screen()["selection"]
        return talk, screen

    async def _effect(self, talk: Talk, decision: VoiceDecision) -> dict[str, Any]:
        """What the user ends up with. The words of a confirmation do not count, those of a question or a problem do."""
        services = talk.services
        assert services.sld is not None
        asked = decision.question or (None if decision.actions else decision.say)
        pending = talk.session.drawing.pending
        lit = (
            pending if pending and pending.decision and pending.draft is None else None
        )  # it needs the camera
        return {
            "kind": decision.kind,
            "actions": decision.actions,
            "ask": decision.ask,
            "asked": (asked or "") if decision.kind != "chat" else "",
            "after_yes": lit and lit.decision and [lit.decision.actions, lit.looking and lit.looking.source],
            "feeders": [(await services.networks.get(f)).model_dump(mode="json") for f in (CODE, OTHER)],
            "bars": bar_directions((await services.sld.get(CODE)).diagram),
        }

    async def reference(self, item: dict[str, Any], expected: dict[str, Any]) -> dict[str, Any]:
        talk, screen = await self._workspace(item)
        wanted = [(name, args) for name, args in expected.get("calls", [])]
        if expected.get("kind") == "chat":
            wanted.append(("plan_network", {"request": item["said"]}))
        talk.llm.steps = [calls(*wanted)]
        if "shown" in item:
            talk.llm.steps.insert(0, calls(("look", {"question": "?", "source": expected["look"]})))
        decision = await talk.rt.decide(item["said"], screen, session=talk.session)
        if "shown" in item:
            decision = await show(talk.rt, decision, item, screen)
        effect = await self._effect(talk, decision)
        await talk.rt.aclose()
        return effect

    async def case(self, item: dict[str, Any], llm: Any, mode: str) -> Case:
        accepted = [
            (e, await self.reference(item, e) if "calls" in e or "kind" in e else None)
            for e in item["expect"]
        ]
        talk, screen = await self._workspace(item)
        talk.services.extras["llm"], talk.services.settings.voice_agent = llm, mode  # type: ignore[assignment]

        async def judge(
            decision: VoiceDecision | None, applied: VoiceDecision | None, looked: str | None
        ) -> bool:
            if decision is None:
                return False
            got = await self._effect(talk, decision)

            def same(expected: dict[str, Any], one: dict[str, Any] | None) -> bool:
                if expected.get("look") != looked:  # nor is one taken that nobody needs
                    return False
                if "answer" in expected and not (decision.is_answer and says(decision, expected["answer"])):
                    return False
                if any(says(decision, [[name]]) for name in expected.get("never", [])):
                    return False
                if one is None:  # nothing else may have happened
                    return decision.kind == "none" and not decision.actions and decision.ask is None
                # a problem is told as well when all that is left to do is to take back what went before
                told = (
                    {"asked": decision.say or ""} if applied and one["asked"] and not one["actions"] else {}
                )
                wanted = {**one, "actions": after(one["actions"], applied, screen)}
                return _comparable({**got, **told}) == _comparable(wanted)

            return any(same(expected, one) for expected, one in accepted)

        return Case(talk.rt, screen, talk.session, judge)


def _comparable(effect: dict[str, Any]) -> dict[str, Any]:
    """An effect as it is compared: "Remove line S5 and line S6?" asks the same as "Remove line S6 and line S5?"."""
    kind = "ui" if effect["kind"] == "none" and effect["actions"] else effect["kind"]
    asked = re.sub(r" \([^)]*\)", "", effect["asked"])
    return {**effect, "kind": kind, "asked": sorted(re.findall(r"[\w.]+", asked))}


async def show(
    rt: VoiceRuntime, decision: VoiceDecision, item: dict[str, Any], screen: dict[str, Any]
) -> VoiceDecision:
    """The browser sends the picture that was asked for."""
    assert decision.look, item["said"]
    return await rt.look(decision.look, picture(item["shown"]), screen, session_id="tab-1")


def says(decision: VoiceDecision, groups: list[list[str]]) -> bool:
    """Whether the answer names one of each group."""
    said = names_in(decision.say or "")
    return all(any(letters(name) in said for name in group) for group in groups)


def plain(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower())


@pytest.mark.parametrize("name", ["draw", "draw_holdout", "ask", "ask_holdout", "camera", "camera_holdout"])
async def test_the_reference_calls_of_the_sets_do_something(
    name: str, test_settings: Settings, cyme_result: CymeImportResult, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = load(name)
    drawing = Drawing(test_settings, cyme_result.hierarchy, data)
    # they are right as they are: the checks of a call against the words must find nothing to put right
    place_said = Draft._place_said

    def no_other_place(self: Draft, target: Any, refs: Any, heard: str) -> list[str]:
        assert place_said(self, target, refs, heard) == [], heard
        return []

    def left_as_they_are(wanted: Sequence[ToolCall], heard: str) -> list[ToolCall]:
        assert as_said(wanted, heard) == list(wanted), heard
        return list(wanted)

    monkeypatch.setattr(Draft, "_place_said", no_other_place)
    monkeypatch.setattr("gridwright.voice.toolbox.as_said", left_as_they_are)
    idle = await drawing.reference({"said": "-"}, {"kind": "chat"})
    idling = []  # only allowed where the item says so ("nothing": what the app then says)
    for item in data["items"]:
        for expected in item["expect"]:
            if not {"calls", "kind"} & set(expected):
                continue
            effect = await drawing.reference(item, expected)
            assert effect["kind"] == expected.get("kind", effect["kind"]), item["said"]
            if "calls" in expected:
                changed = effect["feeders"] != idle["feeders"] or effect["bars"] != idle["bars"]
                if not (effect["actions"] or effect["ask"] or changed) and (
                    expected.get("nothing", "?") not in effect["asked"]
                ):
                    idling.append((item["said"], effect["asked"]))
    assert idling == []


@pytest.mark.parametrize("name", ["holdout", "draw_holdout", "ask_holdout", "camera_holdout", "talk_holdout"])
def test_the_held_out_sets_are_not_in_the_prompts(name: str) -> None:
    held_out = [i["said"] for i in load(name)["items"]]
    prompts = SYSTEM_PROMPT + LOOK_PROMPT + CAMERA_PROMPT + CAMERA_LOOK_PROMPT
    shown = plain(prompts + json.dumps([*TOOLS, LOOK, *with_camera([LOOK])]))
    assert [said for said in held_out if plain(said) in shown] == []

    def runs(text: str, n: int = 5) -> set[tuple[str, ...]]:
        words = plain(text).split()
        return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}

    told = set().union(*(runs(sentence) for sentence in builtin_catalogue().spoken))  # to speech recognition
    assert [said for said in held_out if runs(said) & told] == []


@pytest.mark.skipif(not LIVE, reason="live voice-model eval: set GRIDWRIGHT_EVAL_VOICE_LIVE=1")
async def test_voice_agent_command_set(services: Services, cyme_result: CymeImportResult) -> None:
    data, real = load(SET_NAME), Settings()  # the real configuration (backend/.env)
    gateway = LLMGateway(real)
    await gateway.capabilities.refresh_if_stale()
    recording = Recording(gateway)
    drawing = Drawing(services.settings, cyme_result.hierarchy, data) if "feeder" in data else None
    shared = runtime_for(services, recording, mode=real.voice_agent)

    async def looking(item: dict[str, Any]) -> Case:
        screen = {**data["screen"], **item.get("screen", {})}

        async def judge(
            decision: VoiceDecision | None, applied: VoiceDecision | None, looked: str | None
        ) -> bool:
            return matches(decision, item, applied, screen) and looked is None

        return Case(shared, screen, shared.session(), judge)

    rows: list[dict[str, Any]] = []
    before = earlier()
    for index, item in enumerate(data["items"]):
        if not ONLY.search(item["said"]):
            continue
        case = await (drawing.case(item, recording, real.voice_agent) if drawing else looking(item))
        rt, screen = case.rt, case.screen
        wav = Path(AUDIO_DIR, f"item_{index:02d}.wav") if AUDIO_DIR else None
        heard = item["said"]
        recording.calls, sent, tries = [], recording.requests, recording.tries
        old = before.get(item["said"], {})
        first, task = None, None
        early_ms = None
        if wav is not None and (txt := wav.with_suffix(".txt")).is_file():
            heard = txt.read_text(encoding="utf-8").strip()
        roles = ("voice", "voice_text", "voice_look") if heard == old.get("heard") else ("voice",)
        recording.answered = [answer for answer in old.get("calls", []) if answer[0] in roles]
        if wav is not None:
            replayed = bool(recording.answered) and recording.answered[0][0] == "voice"
            started = time.perf_counter()
            task = rt.start_agent(wav.read_bytes(), parse_context(screen), case.session)
            first = (await task).decision if task is not None else None
            early_ms = round((time.perf_counter() - started) * 1000)
            if replayed:
                early_ms = old["early_ms"]
        applied = first if first is not None and view_only(first, parse_context(screen)) else None
        started = time.perf_counter()
        decision = await rt.decide(heard, screen, early=task, session=case.session, applied=applied)
        read_ms = round((time.perf_counter() - started) * 1000)
        looked, seen_ms = decision.look_at if decision.look else None, None
        if looked and "shown" in item:
            started = time.perf_counter()
            decision = await show(rt, decision, item, screen)
            seen_ms = round((time.perf_counter() - started) * 1000)
        early_ok = await case.judge(applied, None, None) if applied is not None else None
        ok = await case.judge(decision, applied, looked)
        corrected = ok and early_ok is False  # something else was on screen for a moment
        rows.append(
            {
                "said": item["said"],
                "heard": heard,
                "ok": ok,
                "corrected": corrected,
                "early": applied is not None,
                "early_ok": early_ok,
                "unwanted_chat": decision.kind == "chat"
                and not any(e.get("kind") == "chat" for e in item["expect"]),
                "tier": decision.tier,
                "kind": decision.kind,
                "done": done(decision),
                "early_done": done(first),
                "looked": looked,
                "early_ms": early_ms,
                "read_ms": read_ms,
                "seen_ms": seen_ms,
                "sent": recording.requests - sent,
                "calls": recording.calls,
            }
        )
        if drawing:
            await rt.aclose()
        await asyncio.sleep(PACE_S * max(recording.requests - sent, recording.tries - tries))
    await gateway.close()
    early = [r for r in rows if r["early"]]
    read = sorted(
        r["read_ms"] for r in rows if r["sent"] and any(role == "voice_text" for role, _ in r["calls"])
    )
    seen = [r["seen_ms"] for r in rows if r["seen_ms"] is not None]
    report = {
        "set": SET_NAME,
        "mode": real.voice_agent,
        "items": len(rows),
        "exact": round(sum(r["ok"] for r in rows) / len(rows), 3),
        "corrected": sum(r["corrected"] for r in rows),
        "early": len(early),
        "early_ok": sum(r["early_ok"] for r in early),
        "by_catalogue": sum(1 for r in rows if r["tier"] == 1),
        "unwanted_chat_turns": sum(r["unwanted_chat"] for r in rows),
        "fallbacks": sum(1 for r in rows if r["tier"] == 3),
        "early_p50_ms": statistics.median(r["early_ms"] for r in early) if early else None,
        "read_p50_ms": statistics.median(read) if read else None,
        "read_p95_ms": read[math.ceil(0.95 * len(read)) - 1] if read else None,
        "seen_p50_ms": statistics.median(seen) if seen else None,
        "requests": recording.requests,
        "rows": rows,
    }
    out = BACKEND_DIR / "var" / "voice-eval.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    print({k: v for k, v in report.items() if k != "rows"})
    if SET_NAME in ("control", "draw", "ask", "camera"):
        assert report["exact"] >= 0.95
