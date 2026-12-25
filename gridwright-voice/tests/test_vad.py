from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from gridwright_voice.audio import decode_file
from gridwright_voice.vad import FRAME_SAMPLES, EnergyVad, SileroVad, Vad, make_vad_factory, silero_available
from synth import silence, tone

SAMPLES = Path(__file__).resolve().parents[1] / "var" / "samples"
needs_silero = pytest.mark.skipif(not silero_available(), reason="faster-whisper / onnxruntime not installed")


def frames(audio: np.ndarray) -> list[np.ndarray]:
    usable = len(audio) - len(audio) % FRAME_SAMPLES
    return [audio[i : i + FRAME_SAMPLES] for i in range(0, usable, FRAME_SAMPLES)]


def test_energy_vad_separates_tone_from_silence() -> None:
    vad = EnergyVad(-45.0)
    assert isinstance(vad, Vad)
    assert all(vad(f) > 0.99 for f in frames(tone(320)))
    assert all(vad(f) < 0.01 for f in frames(silence(320)))
    assert vad(np.zeros(0, dtype=np.float32)) < 0.01


def test_energy_vad_threshold_is_a_level() -> None:
    quiet = tone(64, amp=0.003)  # about -53 dBFS
    assert EnergyVad(-45.0)(quiet[:FRAME_SAMPLES]) < 0.1
    assert EnergyVad(-60.0)(quiet[:FRAME_SAMPLES]) > 0.9


def test_factory_honours_the_setting() -> None:
    factory, name = make_vad_factory("energy", -40.0)
    assert name == "energy"
    vad = factory()
    assert isinstance(vad, EnergyVad)
    assert vad.threshold_db == -40.0
    with pytest.raises(ValueError, match="Unknown VAD"):
        make_vad_factory("webrtc")


@needs_silero
def test_auto_prefers_silero_when_installed() -> None:
    factory, name = make_vad_factory("auto")
    assert name == "silero"
    assert isinstance(factory(), SileroVad)


@needs_silero
def test_silero_is_quiet_on_silence_and_tones() -> None:
    vad = SileroVad()
    assert max(vad(f) for f in frames(silence(640))) < 0.2
    # a pure tone is not speech: this is why Silero beats the energy detector on fans and beeps
    assert np.mean([vad(f) for f in frames(tone(640))]) < 0.5


@needs_silero
def test_silero_checks_frame_size_and_resets_state() -> None:
    vad = SileroVad()
    with pytest.raises(ValueError, match="512"):
        vad(np.zeros(480, dtype=np.float32))
    first = [vad(f) for f in frames(tone(320, amp=0.1))]
    vad.reset()
    again = [vad(f) for f in frames(tone(320, amp=0.1))]
    assert np.allclose(first, again, atol=1e-6)


@needs_silero
@pytest.mark.skipif(not (SAMPLES / "switch_to_schematic.wav").exists(), reason="no synthesised samples in var/")
def test_silero_detects_real_speech() -> None:
    vad = SileroVad()
    probs = [vad(f) for f in frames(decode_file(SAMPLES / "switch_to_schematic.wav"))]
    assert max(probs) > 0.8
    assert sum(p > 0.5 for p in probs) * 32 > 400  # at least 0.4 s of the phrase is speech
