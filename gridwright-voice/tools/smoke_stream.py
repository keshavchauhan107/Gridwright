"""Smoke test: stream every sample to a running `gridwright-voice serve` like a microphone and tabulate the results.

Frames of 40 ms are sent in real time, 1.2 s of silence follows each clip, then `stop`. The latency is measured from
the end of speech in the clip (energy above -40 dBFS) to the arrival of the final, which is what the user feels.
A sample is correct when the final's words equal its file name's ("what_if_load_grows_by_twenty_percent.wav";
"20%" counts as "twenty percent"). Usage, from gridwright-voice/ with the gridwright-voice venv and a service running:

    python tools/smoke_stream.py ws://127.0.0.1:8096/v1/stream var/samples/*.wav
"""

from __future__ import annotations

import asyncio
import re
import statistics
import sys
from pathlib import Path

from vocabulary import HOTWORDS, PROMPT

from gridwright_voice.audio import decode_file
from gridwright_voice.client import stream_audio


def words(text: str) -> list[str]:
    text = text.lower().replace("%", " percent").replace("20", "twenty")
    return re.findall(r"[a-z]+", text)


async def main() -> None:
    url, files = sys.argv[1], [Path(f) for f in sys.argv[2:]]
    latencies: list[int] = []
    service: list[int] = []
    correct = 0
    model = ""
    for path in files:
        report = await stream_audio(
            url,
            decode_file(path),
            frame_ms=40,
            realtime=True,
            tail_ms=1200,
            language="en",
            prompt=PROMPT,
            hotwords=HOTWORDS,
        )
        ready = report.of_type("ready")[0].event
        model = f"{ready['model']} on {ready['device']}"
        finals = report.finals()
        text = " | ".join(f.event["text"] for f in finals)
        ok = words(text) == path.stem.split("_")
        correct += ok
        lat = report.latency_from_speech_end_ms()
        latencies.extend(lat)
        own = [f.event["latency_ms"] for f in finals]
        service.extend(own)
        partials = len(report.of_type("partial"))
        sys.stdout.write(
            f"{'ok ' if ok else 'BAD'} {path.stem:<42} finals={len(finals)} partials={partials} "
            f"speech_end->final={lat} ms service={own} ms | {text}\n"
        )
    sys.stdout.write(
        f"{model}: {correct}/{len(files)} correct; speech end -> final median {statistics.median(latencies):.0f} ms "
        f"(min {min(latencies)}, max {max(latencies)}); service latency_ms median {statistics.median(service):.0f}\n"
    )


if __name__ == "__main__":
    asyncio.run(main())
