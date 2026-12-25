"""Does the vocabulary bias (prompt + hotwords) cost inference time? An interleaved A/B in one process.

Alternating the two arms on the same files means machine drift (thermal throttling, other load) hits both equally;
separate runs on a shared laptop differed by 3x for the same model. Usage, from gridwright-voice/ with the gridwright-voice venv:

    python tools/ab_bias.py small var/samples/switch_to_schematic.wav var/samples/confirm.wav
"""

from __future__ import annotations

import statistics
import sys
from pathlib import Path

from vocabulary import HOTWORDS, PROMPT

from gridwright_voice.audio import decode_file
from gridwright_voice.config import get_settings
from gridwright_voice.stt import FasterWhisperStt, TranscribeOptions, options_for


def main() -> None:
    model, files = sys.argv[1], [Path(f) for f in sys.argv[2:]]
    settings = get_settings().model_copy(update={"model": model})
    stt = FasterWhisperStt(settings)
    stt.load()
    arms: dict[str, TranscribeOptions] = {
        "plain": options_for(settings, "en"),
        "bias": options_for(settings, "en", PROMPT, HOTWORDS),
    }
    times: dict[str, list[float]] = {name: [] for name in arms}
    stt.transcribe(decode_file(files[0]), arms["plain"])  # warm-up
    for round_ in range(2):
        order = list(arms) if round_ % 2 == 0 else list(reversed(arms))
        for path in files:
            audio = decode_file(path)
            for name in order:
                result = stt.transcribe(audio, arms[name])
                times[name].append(result.inference_ms)
                sys.stdout.write(f"{name:5} {result.inference_ms:7.0f} ms  {path.name}: {result.text}\n")
    for name, values in times.items():
        median, mean = statistics.median(values), statistics.mean(values)
        sys.stdout.write(f"{model} {name}: median {median:.0f} ms, mean {mean:.0f} ms\n")


if __name__ == "__main__":
    main()
