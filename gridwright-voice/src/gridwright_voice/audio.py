"""Audio in: PCM16LE bytes to float32, resampling, file decoding.

Whisper and Silero both want 16 kHz mono float32 in [-1, 1]. The stream sends PCM16LE frames of any size (a frame may
even split a sample across two messages), and a client may send another rate, so the decoder and resampler carry state
between frames instead of treating each frame alone.
"""

from __future__ import annotations

import io
import wave
from pathlib import Path
from typing import BinaryIO

import numpy as np

from gridwright_voice.errors import BadAudio

TARGET_RATE = 16000
MIN_RATE = 8000
MAX_RATE = 48000


def pcm16le_to_float32(data: bytes) -> np.ndarray:
    """Whole samples only; an odd trailing byte is an error here (use ``Pcm16Decoder`` for streams)."""
    if len(data) % 2:
        raise BadAudio("PCM16 data has an odd number of bytes")
    return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0


def float32_to_pcm16le(audio: np.ndarray) -> bytes:
    """The inverse: for the voice, the stream client and tests."""
    clipped = np.clip(audio, -1.0, 32767 / 32768)
    return (clipped * 32768.0).astype("<i2").tobytes()


class Pcm16Decoder:
    """Decodes a PCM16LE byte stream frame by frame, keeping a split sample's first byte for the next frame."""

    def __init__(self) -> None:
        self._carry = b""

    def decode(self, data: bytes) -> np.ndarray:
        data = self._carry + data
        whole = len(data) - (len(data) % 2)
        self._carry = data[whole:]
        return pcm16le_to_float32(data[:whole])


def _lowpass_taps(ratio: float, taps: int = 63) -> np.ndarray:
    """Hann-windowed sinc with its cut-off at the output Nyquist, so downsampling does not alias."""
    cutoff = 0.5 / ratio  # cycles per input sample
    n = np.arange(taps) - (taps - 1) / 2
    h = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hanning(taps)
    return (h / h.sum()).astype(np.float32)


class StreamResampler:
    """Linear-interpolation resampler that is continuous across frames, with an anti-alias FIR when downsampling.

    Speech for recognition does not need a polyphase resampler; continuity matters more (a click at every frame
    boundary would look like speech to the VAD).
    """

    def __init__(self, src_rate: int, dst_rate: int = TARGET_RATE) -> None:
        if not (MIN_RATE <= src_rate <= MAX_RATE):
            raise BadAudio(f"sample_rate must be between {MIN_RATE} and {MAX_RATE} Hz, got {src_rate}")
        self.src_rate = src_rate
        self.dst_rate = dst_rate
        self._ratio = src_rate / dst_rate
        self._taps = _lowpass_taps(self._ratio) if src_rate > dst_rate else None
        self._fir_tail = np.zeros(0 if self._taps is None else len(self._taps) - 1, dtype=np.float32)
        self._buf = np.zeros(0, dtype=np.float32)
        self._pos = 0.0  # position of the next output sample, in input samples from the start of _buf

    def process(self, audio: np.ndarray) -> np.ndarray:
        if self.src_rate == self.dst_rate:
            return audio.astype(np.float32, copy=False)
        x = audio.astype(np.float32, copy=False)
        if self._taps is not None:
            joined = np.concatenate([self._fir_tail, x])
            self._fir_tail = joined[len(joined) - (len(self._taps) - 1) :]
            x = np.convolve(joined, self._taps, mode="valid").astype(np.float32)
        buf = np.concatenate([self._buf, x])
        last = len(buf) - 1
        if last < self._pos:
            self._buf = buf
            return np.zeros(0, dtype=np.float32)
        count = int(np.floor((last - self._pos) / self._ratio)) + 1
        positions = self._pos + self._ratio * np.arange(count)
        out = np.interp(positions, np.arange(len(buf)), buf).astype(np.float32)
        next_pos = self._pos + self._ratio * count
        drop = min(int(np.floor(next_pos)), len(buf))
        self._buf = buf[drop:]
        self._pos = next_pos - drop
        return out


def resample(audio: np.ndarray, src_rate: int, dst_rate: int = TARGET_RATE) -> np.ndarray:
    """One-shot resampling of a whole clip."""
    return StreamResampler(src_rate, dst_rate).process(audio)


def resample_clip(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """The same for listening: exact up to the lower rate's limit, by cutting the spectrum. It needs the whole clip."""
    if src_rate == dst_rate or not len(audio):
        return audio.astype(np.float32, copy=False)
    count = max(1, round(len(audio) * dst_rate / src_rate))
    spectrum = np.fft.rfft(audio)
    return (np.fft.irfft(spectrum[: count // 2 + 1], count) * (count / len(audio))).astype(np.float32)


def wav_file(audio: np.ndarray, rate: int) -> bytes:
    """Mono float32 as a 16-bit WAV file."""
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(float32_to_pcm16le(audio))
    return out.getvalue()


def _decode_wav(source: BinaryIO, sample_rate: int) -> np.ndarray:
    try:
        with wave.open(source, "rb") as wav:
            channels, width, rate = wav.getnchannels(), wav.getsampwidth(), wav.getframerate()
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError) as exc:
        raise BadAudio(f"Not a readable WAV file: {exc}") from exc
    if width != 2:
        raise BadAudio("Only 16-bit WAV can be read without faster-whisper installed")
    audio = pcm16le_to_float32(frames)
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1).astype(np.float32)
    return resample(audio, rate, sample_rate) if rate != sample_rate else audio


def _decode_av(source: BinaryIO, sample_rate: int) -> np.ndarray:
    """PyAV decoding, the same steps as faster-whisper's ``decode_audio``.

    faster-whisper 1.2.1 calls ``av.open(..., metadata_errors=...)``, which PyAV 19 no longer accepts, so its helper
    fails on the versions uv resolves today. PyAV itself is the dependency that matters; it comes with the stt extra.
    """
    import av

    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=sample_rate)
    parts: list[np.ndarray] = []
    with av.open(source, mode="r") as container:
        frames = container.decode(audio=0)
        while True:
            try:
                frame = next(frames)
            except StopIteration:
                break
            except av.error.InvalidDataError:  # a damaged packet: skip it, as faster-whisper does
                continue
            parts.extend(out.to_ndarray().reshape(-1) for out in resampler.resample(frame))
        parts.extend(out.to_ndarray().reshape(-1) for out in resampler.resample(None))
    if not parts:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(parts).astype(np.float32) / 32768.0


def decode_file(source: str | Path | bytes | BinaryIO, sample_rate: int = TARGET_RATE) -> np.ndarray:
    """Any audio file to mono float32 at ``sample_rate``.

    Uses PyAV (installed with faster-whisper: MP3, M4A, OGG, WebM, FLAC, WAV...) when available, else 16-bit WAV
    through the standard library, which keeps the base install and the tests free of native codecs.
    """
    stream: BinaryIO
    if isinstance(source, bytes):
        stream = io.BytesIO(source)
    elif isinstance(source, str | Path):
        path = Path(source)
        if not path.is_file():
            raise BadAudio(f"No such file: {path}")
        stream = io.BytesIO(path.read_bytes())
    else:
        stream = source
    try:
        import av  # noqa: F401
    except ImportError:
        return _decode_wav(stream, sample_rate)
    try:
        return _decode_av(stream, sample_rate)
    except Exception as exc:  # PyAV raises many error types for unreadable input
        raise BadAudio(f"Could not decode the audio: {exc}") from exc
