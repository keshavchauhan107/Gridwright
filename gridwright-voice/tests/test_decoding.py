"""How a clip is decoded, and what limits its transcript: the length of the clip, and a phrase repeated over and over is cut
to one."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from gridwright_voice.config import ModelChoice
from gridwright_voice.stt import SAMPLE_RATE, FasterWhisperStt, TranscribeOptions, options_for, without_loop
from synth import make_settings


@pytest.mark.parametrize(
    ("text", "seconds", "expected"),
    [
        ("zoom in, " * 40 + "zoom", 1.0, "zoom in"),
        ("Zoom to it. zoom to it, zoom to it, zoom to it, zoom to", 1.2, "Zoom to it."),
        ("Please zoom in zoom in zoom in zoom in zoom in", 1.0, "Please zoom in"),
        ("no no no no no no no", 0.8, "no"),
        ("zoom in, zoom in, zoom in", 2.4, "zoom in, zoom in, zoom in"),  # said three times
        ("A 20 kVA load on each " + "_" * 300, 4.0, "A 20 kVA load on each"),
        ("Well... zoom in", 1.0, "Well... zoom in"),
        ("add two lines and then two transformers of 75 kVA", 1.0, "add two lines and then two transformers of 75 kVA"),
        ("", 1.0, ""),
    ],
)
def test_a_repetition_loop_is_cut_to_one_phrase(text: str, seconds: float, expected: str) -> None:
    assert without_loop(text, seconds) == expected


class FakeModel:
    """As much of ``WhisperModel`` as ``transcribe`` uses: a token is a word."""

    max_length = 448

    def __init__(self, text: str = "zoom in", avg_logprob: float = -0.02) -> None:
        self.text = text
        self.avg_logprob = avg_logprob
        self.calls: list[dict[str, Any]] = []
        self.hf_tokenizer = SimpleNamespace(encode=lambda text, add_special_tokens: SimpleNamespace(ids=text.split()))

    def transcribe(self, audio: np.ndarray, **kwargs: Any) -> tuple[list[Any], Any]:
        self.calls.append(kwargs)
        segment = SimpleNamespace(
            start=0.0,
            end=1.0,
            text=self.text,
            avg_logprob=self.avg_logprob,
            no_speech_prob=0.01,
            compression_ratio=26.4,
        )
        return [segment], SimpleNamespace(language="en")


def engine(model: FakeModel) -> FasterWhisperStt:
    stt = FasterWhisperStt(make_settings(), ModelChoice("base", "cpu", "int8"))
    stt._model = model
    return stt


@pytest.mark.parametrize(
    ("seconds", "prompt_words", "hotwords", "limit"),
    [
        (1.0, 0, 0, 49),  # 24 and 25 a second
        (4.0, 50, 10, 124),
        (15.0, 150, 20, 273),  # what 448 leaves beside the hints and five marks
        (15.0, 900, 0, 220),  # a hint is cut to half the context
        (90.0, 0, 0, 443),  # a file is decoded in windows of 30 s
    ],
)
def test_the_text_is_bounded_by_the_length_of_the_clip(
    seconds: float, prompt_words: int, hotwords: int, limit: int
) -> None:
    model = FakeModel()
    options = TranscribeOptions(language="en", prompt="word " * prompt_words, hotwords=("term",) * hotwords)
    engine(model).transcribe(np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32), options)
    assert model.calls[0]["max_new_tokens"] == limit


@pytest.mark.parametrize(
    ("avg_logprob", "fast", "beams"),
    [
        (-0.05, False, [1]),
        (-0.6, False, [1, 5]),  # a name it does not know, a mumbled word
        (-0.6, True, [1]),  # a partial
    ],
)
def test_a_final_the_quick_pass_is_unsure_of_is_searched_wider(
    avg_logprob: float, fast: bool, beams: list[int]
) -> None:
    model = FakeModel(avg_logprob=avg_logprob)
    engine(model).transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), options_for(make_settings(), "en", fast=fast))
    assert [c["beam_size"] for c in model.calls] == beams


@pytest.mark.parametrize(("seconds", "hints"), [(0.8, ["terms", None]), (2.0, ["terms", "terms"])])
def test_a_word_it_is_unsure_of_is_heard_again_without_the_hint(seconds: float, hints: list[str | None]) -> None:
    """With it, "no" became a sentence of the hint: "Change the rating of TR 4."."""
    model = FakeModel(avg_logprob=-0.9)
    audio = np.zeros(int(seconds * SAMPLE_RATE), dtype=np.float32)
    engine(model).transcribe(audio, options_for(make_settings(), "en", "terms", ["term"]))
    assert [c["initial_prompt"] for c in model.calls] == hints
    assert [c["hotwords"] is None for c in model.calls] == [h is None for h in hints]


def test_a_loop_does_not_reach_the_client() -> None:
    audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
    result = engine(FakeModel("zoom in, " * 24)).transcribe(audio, TranscribeOptions(language="en"))
    assert result.text == "zoom in"
