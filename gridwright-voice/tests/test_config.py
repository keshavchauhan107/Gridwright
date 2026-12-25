from __future__ import annotations

import pytest
from pydantic import ValidationError

from gridwright_voice.config import PROJECT_DIR, Settings, resolve_model, whisper_language
from gridwright_voice.stt import MAX_HOTWORDS, MAX_PROMPT_CHARS, options_for
from synth import make_settings


def test_defaults_match_the_design() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.port == 8096
    assert (s.partial_interval_ms, s.silence_ms, s.min_speech_ms, s.max_utterance_s) == (600, 500, 200, 15.0)
    assert s.sample_rate == 16000
    assert s.model == "auto"
    assert s.language == "en"
    # models are large: never inside the repo (OneDrive)
    assert PROJECT_DIR not in s.models_dir.parents


def test_auto_on_cpu_is_small_int8() -> None:
    choice = resolve_model(make_settings(), cuda_devices=0)
    assert (choice.model, choice.device, choice.compute_type) == ("small", "cpu", "int8")


def test_auto_on_cuda_is_turbo_float16() -> None:
    choice = resolve_model(make_settings(), cuda_devices=1)
    assert (choice.model, choice.device, choice.compute_type) == ("large-v3-turbo", "cuda", "float16")


def test_explicit_values_win_over_auto() -> None:
    s = make_settings(model="tiny", device="cpu", compute_type="float32")
    choice = resolve_model(s, cuda_devices=2)
    assert (choice.model, choice.device, choice.compute_type) == ("tiny", "cpu", "float32")


def test_forced_cuda_picks_the_cuda_defaults() -> None:
    choice = resolve_model(make_settings(device="cuda"), cuda_devices=0)
    assert (choice.model, choice.compute_type) == ("large-v3-turbo", "float16")


def test_language_auto_means_detect() -> None:
    assert whisper_language("auto") is None
    assert whisper_language(None) is None
    assert whisper_language("hi") == "hi"


def test_environment_prefix_and_blank_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRIDWRIGHT_VOICE_PORT", "9001")
    monkeypatch.setenv("GRIDWRIGHT_VOICE_API_KEY", "   ")
    monkeypatch.setenv("GRIDWRIGHT_VOICE_LANGUAGE", "auto")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.port == 9001
    assert s.api_key is None
    assert s.language == "auto"


def test_relative_models_dir_is_under_the_project() -> None:
    assert make_settings(models_dir="var/models").models_dir == PROJECT_DIR / "var" / "models"


@pytest.mark.parametrize(
    "field_value",
    [{"language": "fr"}, {"device": "tpu"}, {"silence_ms": 10}, {"max_utterance_s": 60}, {"vad": "webrtc"}],
)
def test_invalid_settings_are_rejected(field_value: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        make_settings(**field_value)


def test_request_options_override_settings_and_are_capped() -> None:
    s = make_settings(language="en", beam_size=3)
    words = [f" w{i} " for i in range(MAX_HOTWORDS + 10)] + ["", "  "]
    opts = options_for(s, "hi", "x" * (MAX_PROMPT_CHARS + 50), words)
    assert opts.language == "hi"
    assert opts.beam_size == 3
    assert opts.prompt is not None and len(opts.prompt) == MAX_PROMPT_CHARS
    assert len(opts.hotwords) == MAX_HOTWORDS
    assert opts.hotwords[0] == "w0"
    assert not opts.fast


def test_request_options_fall_back_to_settings() -> None:
    opts = options_for(make_settings(language="auto"), None, "", None)
    assert opts.language is None
    assert opts.prompt is None
    assert opts.hotwords == ()
