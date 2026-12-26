"""The utterance audio for the voice agent (docs/voice-agent.md sections 4 and 11).

The stream proxy relays the browser's PCM (16 kHz mono PCM16LE) to Gridwright Voice and keeps the last
``RING_SECONDS`` of it here. Gridwright Voice's ``speech_end`` and ``final`` events say where an utterance lies on
the stream's audio clock (milliseconds of audio since the start), so the proxy can cut out the very samples Whisper
transcribes and send them to a model that hears, as a WAV file.
"""

from __future__ import annotations

import struct

SAMPLE_RATE = 16000
RING_SECONDS = 30.0
BYTES_PER_SAMPLE = 2  # PCM16


class PcmRing:
    """The last ``seconds`` of a stream's PCM16 audio, addressable by the audio clock (ms since the stream began)."""

    def __init__(self, seconds: float = RING_SECONDS, rate: int = SAMPLE_RATE) -> None:
        self.rate = rate
        self.max_bytes = int(seconds * rate) * BYTES_PER_SAMPLE
        self._buf = bytearray()
        self._first = 0  # stream byte offset of _buf[0]

    def append(self, data: bytes) -> None:
        self._buf += data
        overflow = len(self._buf) - self.max_bytes
        if overflow > 0:
            overflow += overflow % BYTES_PER_SAMPLE  # stay on a sample boundary
            del self._buf[:overflow]
            self._first += overflow

    @property
    def total_ms(self) -> float:
        """Audio received so far, on the stream's clock."""
        return (self._first + len(self._buf)) / BYTES_PER_SAMPLE * 1000 / self.rate

    def _offset(self, ms: float) -> int:
        samples = round(ms * self.rate / 1000)
        return samples * BYTES_PER_SAMPLE

    def clip(self, start_ms: float, end_ms: float, pad_ms: float = 0.0) -> bytes:
        """The PCM between ``start_ms`` and ``end_ms`` (each widened by ``pad_ms``), within what is still kept;
        empty when that span has already been dropped or not received yet."""
        start = max(self._offset(max(0.0, start_ms - pad_ms)), self._first)
        end = min(self._offset(end_ms + pad_ms), self._first + len(self._buf))
        end -= (end - start) % BYTES_PER_SAMPLE  # whole samples only, even after an odd-sized frame
        if end <= start:
            return b""
        return bytes(self._buf[start - self._first : end - self._first])


def wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    """PCM16LE mono as a WAV file (the format OpenRouter's ``input_audio`` takes everywhere)."""
    data = pcm[: len(pcm) - len(pcm) % BYTES_PER_SAMPLE]
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(data),
        b"WAVE",
        b"fmt ",
        16,  # fmt chunk size
        1,  # PCM
        1,  # mono
        rate,
        rate * BYTES_PER_SAMPLE,  # byte rate
        BYTES_PER_SAMPLE,  # block align
        16,  # bits per sample
        b"data",
        len(data),
    )
    return header + data
