from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest

from gridwright_voice.audio import (
    Pcm16Decoder,
    StreamResampler,
    _decode_wav,
    decode_file,
    float32_to_pcm16le,
    pcm16le_to_float32,
    resample,
)
from gridwright_voice.errors import BadAudio
from synth import SR, tone, wav_bytes


def dominant_hz(audio: np.ndarray, rate: int) -> float:
    spectrum = np.abs(np.fft.rfft(audio * np.hanning(len(audio))))
    return float(np.fft.rfftfreq(len(audio), 1 / rate)[int(np.argmax(spectrum))])


def rms(audio: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(audio))))


def test_pcm_round_trip() -> None:
    audio = tone(100)
    back = pcm16le_to_float32(float32_to_pcm16le(audio))
    assert back.dtype == np.float32
    assert np.allclose(back, audio, atol=1 / 16000)


def test_odd_byte_count_is_rejected() -> None:
    with pytest.raises(BadAudio):
        pcm16le_to_float32(b"\x00\x01\x02")


def test_decoder_carries_a_sample_split_across_frames() -> None:
    data = float32_to_pcm16le(tone(50))
    decoder = Pcm16Decoder()
    pieces = [data[0:3], data[3:4], data[4:1001], data[1001:]]
    out = np.concatenate([decoder.decode(p) for p in pieces])
    assert np.array_equal(out, pcm16le_to_float32(data))


def test_resampling_48k_keeps_length_and_pitch() -> None:
    src = (0.3 * np.sin(2 * np.pi * 440 * np.arange(48000) / 48000)).astype(np.float32)
    out = resample(src, 48000)
    assert abs(len(out) - SR) <= 2
    assert abs(dominant_hz(out, SR) - 440) < 5


def test_resampling_8k_upwards() -> None:
    src = (0.3 * np.sin(2 * np.pi * 300 * np.arange(8000) / 8000)).astype(np.float32)
    out = resample(src, 8000)
    assert abs(len(out) - SR) <= 2
    assert abs(dominant_hz(out, SR) - 300) < 5


def test_downsampling_filters_what_would_alias() -> None:
    t = np.arange(48000) / 48000
    passing = resample((0.3 * np.sin(2 * np.pi * 3000 * t)).astype(np.float32), 48000)
    aliasing = resample((0.3 * np.sin(2 * np.pi * 12000 * t)).astype(np.float32), 48000)
    assert rms(passing) > 0.18
    assert rms(aliasing) < 0.1 * rms(passing)


def test_streaming_resampler_matches_one_shot() -> None:
    src = (0.3 * np.sin(2 * np.pi * 523 * np.arange(44100) / 44100)).astype(np.float32)
    rng = np.random.default_rng(7)
    stream = StreamResampler(44100)
    parts, i = [], 0
    while i < len(src):
        n = int(rng.integers(1, 3000))
        parts.append(stream.process(src[i : i + n]))
        i += n
    chunked = np.concatenate(parts)
    whole = resample(src, 44100)
    n = min(len(chunked), len(whole))
    assert abs(len(chunked) - len(whole)) <= 1
    assert np.allclose(chunked[:n], whole[:n], atol=1e-5)


def test_same_rate_is_untouched() -> None:
    audio = tone(20)
    assert np.array_equal(StreamResampler(SR).process(audio), audio)


@pytest.mark.parametrize("rate", [4000, 96000])
def test_unsupported_rates_are_rejected(rate: int) -> None:
    with pytest.raises(BadAudio):
        StreamResampler(rate)


def test_stdlib_wav_reader_downmixes_and_resamples() -> None:
    data = wav_bytes(tone(500, freq=440), rate=SR, channels=2)
    mono = _decode_wav(io.BytesIO(data), SR)
    assert len(mono) == SR // 2
    assert abs(dominant_hz(mono, SR) - 440) < 5
    at_44k = (0.3 * np.sin(2 * np.pi * 440 * np.arange(22050) / 44100)).astype(np.float32)
    out = _decode_wav(io.BytesIO(wav_bytes(at_44k, rate=44100)), SR)
    assert abs(len(out) - SR // 2) <= 2


@pytest.mark.parametrize("channels", [1, 2])
def test_decode_file_reads_wav_bytes_and_paths(tmp_path: Path, channels: int) -> None:
    data = wav_bytes(tone(300), channels=channels)
    from_bytes = decode_file(data)
    path = tmp_path / "clip.wav"
    path.write_bytes(data)
    from_path = decode_file(path)
    assert abs(len(from_bytes) - int(SR * 0.3)) <= 2
    assert np.allclose(from_bytes, from_path)
    assert from_bytes.dtype == np.float32


def test_decode_file_rejects_garbage_and_missing_files(tmp_path: Path) -> None:
    with pytest.raises(BadAudio):
        decode_file(b"this is not audio at all" * 10)
    with pytest.raises(BadAudio):
        decode_file(tmp_path / "missing.wav")
