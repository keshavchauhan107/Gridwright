"""``gridwright_voice`` command line (``docs/api.md``, section CLI). The only module that writes to stdout."""

from __future__ import annotations

import asyncio
import json
import platform
import statistics
import sys
import time
from pathlib import Path
from typing import Annotated

import typer

from gridwright_voice.config import Settings, get_settings

app = typer.Typer(no_args_is_help=True, help="Gridwright Voice: speech to text, and text to speech, for Gridwright")
models_app = typer.Typer(no_args_is_help=True, help="List and download the models")
app.add_typer(models_app, name="models")

ModelOpt = Annotated[str | None, typer.Option(help="model name or path (default: GRIDWRIGHT_VOICE_MODEL)")]
DeviceOpt = Annotated[str | None, typer.Option(help="auto, cpu or cuda (default: GRIDWRIGHT_VOICE_DEVICE)")]
LanguageOpt = Annotated[str | None, typer.Option(help="en, hi or auto (default: GRIDWRIGHT_VOICE_LANGUAGE)")]
HotwordsOpt = Annotated[str | None, typer.Option(help="comma-separated words to bias towards")]


def _settings(model: str | None = None, device: str | None = None, beam_size: int | None = None) -> Settings:
    update: dict[str, object] = {}
    if model:
        update["model"] = model
    if device:
        update["device"] = device
    if beam_size:
        update["beam_size"] = beam_size
    return get_settings().model_copy(update=update)


def _words(hotwords: str | None) -> list[str]:
    return [w.strip() for w in (hotwords or "").split(",") if w.strip()]


@app.command()
def serve(
    port: Annotated[int | None, typer.Option()] = None, host: Annotated[str | None, typer.Option()] = None
) -> None:
    """Run the HTTP and WebSocket API."""
    import os

    import uvicorn

    from gridwright_voice.stt import raise_priority

    # Into the settings, not only to uvicorn: the app's "ready" log line reports settings.port, and the factory
    # reads the settings in this same process.
    if port:
        os.environ["GRIDWRIGHT_VOICE_PORT"] = str(port)
    if host:
        os.environ["GRIDWRIGHT_VOICE_HOST"] = host
    s = get_settings()
    if s.raise_priority:
        raise_priority()
    uvicorn.run("gridwright_voice.api:create_app", factory=True, host=s.host, port=s.port)


@app.command()
def transcribe(
    file: Path,
    model: ModelOpt = None,
    device: DeviceOpt = None,
    language: LanguageOpt = None,
    prompt: Annotated[str | None, typer.Option(help="initial prompt (vocabulary, style)")] = None,
    hotwords: HotwordsOpt = None,
    as_json: Annotated[bool, typer.Option("--json", help="print verbose JSON")] = False,
) -> None:
    """Transcribe one audio file (any format PyAV reads)."""
    from gridwright_voice.audio import decode_file
    from gridwright_voice.errors import VoiceError
    from gridwright_voice.logging import configure_logging
    from gridwright_voice.stt import FasterWhisperStt, options_for

    settings = _settings(model, device)
    configure_logging("WARNING")
    stt = FasterWhisperStt(settings)
    try:
        audio = decode_file(file)
        t0 = time.perf_counter()
        stt.load()
        load_s = time.perf_counter() - t0
        result = stt.transcribe(audio, options_for(settings, language, prompt, _words(hotwords)))
    except VoiceError as exc:
        typer.echo(json.dumps(exc.to_dict()), err=True)
        raise typer.Exit(2) from exc
    if as_json:
        out = {
            "text": result.text,
            "language": result.language,
            "duration_s": result.duration_s,
            "inference_ms": result.inference_ms,
            "load_s": round(load_s, 2),
            "model": stt.model_name,
            "device": stt.device,
            "compute_type": stt.compute_type,
            "avg_logprob": result.avg_logprob,
            "no_speech_prob": result.no_speech_prob,
        }
        typer.echo(json.dumps(out, indent=1, ensure_ascii=False))
        return
    typer.echo(result.text)
    typer.echo(
        f"[{stt.model_name} {stt.device}/{stt.compute_type}] audio {result.duration_s:.2f} s, "
        f"inference {result.inference_ms:.0f} ms, load {load_s:.1f} s",
        err=True,
    )


@models_app.command("list")
def models_list() -> None:
    """Known models, which one `auto` picks here, and which are downloaded."""
    from gridwright_voice.config import resolve_model
    from gridwright_voice.hub import HUB_MODELS, locate
    from gridwright_voice.stt import available_models, cuda_device_count, model_cached

    settings = _settings()
    choice = resolve_model(settings, cuda_device_count())
    typer.echo(f"models_dir: {settings.models_dir}")
    for name in available_models():
        mark = "*" if name == choice.model else " "
        cached = "downloaded" if model_cached(name, settings.models_dir) else "-"
        typer.echo(f" {mark} {name:<20} {cached}")
    typer.echo(f"(* = the model GRIDWRIGHT_VOICE_MODEL={settings.model} resolves to on {choice.device})")
    for name, small in HUB_MODELS.items():
        cached = "downloaded" if locate(small, settings.models_dir) else f"- ({small.megabytes} MB)"
        typer.echo(f"   {name:<20} {cached}")


@models_app.command("pull")
def models_pull(name: str) -> None:
    """Download a model into GRIDWRIGHT_VOICE_MODELS_DIR: one of Whisper's, smart-turn-v3.2 or supertonic-3."""
    from gridwright_voice.errors import VoiceError
    from gridwright_voice.hub import HUB_MODELS, download
    from gridwright_voice.stt import pull_model

    settings = _settings()
    t0 = time.perf_counter()
    try:
        small = HUB_MODELS.get(name)
        path = str(download(small, settings.models_dir)) if small else pull_model(name, settings.models_dir)
    except VoiceError as exc:
        typer.echo(exc.message, err=True)
        raise typer.Exit(2) from exc
    except Exception as exc:  # hub and network errors
        typer.echo(f"Download failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    size = sum(f.stat().st_size for f in Path(path).rglob("*") if f.is_file())
    typer.echo(f"{name}: {path} ({size / 1e6:.0f} MB, {time.perf_counter() - t0:.0f} s)")


@app.command()
def say(
    text: str,
    out: Annotated[Path, typer.Option(help="the WAV file to write")] = Path("said.wav"),
    voice: Annotated[str | None, typer.Option(help="F1 to F5, M1 to M5 (default: GRIDWRIGHT_VOICE_TTS_VOICE)")] = None,
    speed: Annotated[float | None, typer.Option(min=0.7, max=2.0)] = None,
    steps: Annotated[int | None, typer.Option(min=1, max=16)] = None,
) -> None:
    """Read a text aloud into a WAV file."""
    import numpy as np

    from gridwright_voice.audio import wav_file
    from gridwright_voice.errors import VoiceError
    from gridwright_voice.logging import configure_logging
    from gridwright_voice.stt import cpu_threads
    from gridwright_voice.tts import SPEECH_RATE, SpeechOptions, SupertonicTts, language_of, phrases

    configure_logging("WARNING")
    s = get_settings()
    engine = SupertonicTts(s.models_dir, steps=steps or s.tts_steps, threads=cpu_threads(s.cpu_threads))
    options = SpeechOptions(voice or s.tts_voice, speed or s.tts_speed, language_of(text))
    try:
        t0 = time.perf_counter()
        engine.load()
        t1 = time.perf_counter()
        audio = np.concatenate([engine.speak(p, options) for p in phrases(text)] or [np.zeros(1, dtype=np.float32)])
    except VoiceError as exc:
        typer.echo(exc.message, err=True)
        raise typer.Exit(2) from exc
    out.write_bytes(wav_file(audio, SPEECH_RATE))
    seconds = len(audio) / SPEECH_RATE
    typer.echo(f"{out}: {seconds:.1f} s of speech in {time.perf_counter() - t1:.1f} s (loaded in {t1 - t0:.1f} s)")


@app.command()
def check(model: ModelOpt = None, device: DeviceOpt = None) -> None:
    """Print the device, the resolved model and the VAD, then load the model and run a short transcription."""
    import numpy as np

    from gridwright_voice.config import resolve_model
    from gridwright_voice.errors import VoiceError
    from gridwright_voice.logging import configure_logging
    from gridwright_voice.stt import (
        FasterWhisperStt,
        cuda_device_count,
        faster_whisper_installed,
        locate_model,
        options_for,
    )
    from gridwright_voice.vad import make_vad_factory

    configure_logging("WARNING")
    settings = _settings(model, device)
    cuda = cuda_device_count()
    choice = resolve_model(settings, cuda)
    typer.echo(f"python        {platform.python_version()} ({platform.system()} {platform.machine()})")
    typer.echo(f"cuda devices  {cuda}")
    typer.echo(f"model         {choice.model} on {choice.device} ({choice.compute_type})")
    typer.echo(f"models_dir    {settings.models_dir}")
    for pkg in ("faster_whisper", "ctranslate2", "onnxruntime", "av"):
        try:
            module = __import__(pkg)
            typer.echo(f"{pkg:<13} {getattr(module, '__version__', '?')}")
        except ImportError:
            typer.echo(f"{pkg:<13} not installed")
    try:
        _, vad_name = make_vad_factory(settings.vad, settings.energy_threshold_db)
        typer.echo(f"vad           {vad_name}")
    except VoiceError as exc:
        typer.echo(f"vad           unavailable: {exc.message}")
    if not faster_whisper_installed():
        typer.echo("faster-whisper is not installed: uv sync --extra stt", err=True)
        raise typer.Exit(1)
    local = locate_model(choice.model, settings.models_dir)
    if local is None:
        typer.echo("model files   not found locally: downloading from Hugging Face")
    else:
        typer.echo(f"model files   found locally ({local.source}: {local.path})")
    stt = FasterWhisperStt(settings, choice)
    try:
        t0 = time.perf_counter()
        stt.load()
        source = stt.model_files.source if stt.model_files else "?"
        typer.echo(f"load          {time.perf_counter() - t0:.1f} s (files from {source})")
        tone = (0.1 * np.sin(2 * np.pi * 220 * np.arange(16000) / 16000)).astype(np.float32)
        result = stt.transcribe(tone, options_for(settings))
        typer.echo(f"test run      {result.inference_ms:.0f} ms for 1.0 s of audio (text: {result.text!r})")
    except VoiceError as exc:
        typer.echo(f"FAILED: {exc.message}", err=True)
        raise typer.Exit(1) from exc
    typer.echo("ok")


@app.command()
def bench(
    files: list[Path],
    runs: Annotated[int, typer.Option(min=1)] = 3,
    model: ModelOpt = None,
    device: DeviceOpt = None,
    beam_size: Annotated[int | None, typer.Option(min=1, max=10)] = None,
    language: LanguageOpt = None,
    prompt: Annotated[str | None, typer.Option()] = None,
    hotwords: HotwordsOpt = None,
) -> None:
    """Inference time per file (after one warm-up), real-time factor and the transcript."""
    from gridwright_voice.audio import decode_file
    from gridwright_voice.logging import configure_logging
    from gridwright_voice.stt import FasterWhisperStt, options_for

    configure_logging("WARNING")
    settings = _settings(model, device, beam_size)
    stt = FasterWhisperStt(settings)
    t0 = time.perf_counter()
    stt.load()
    typer.echo(
        f"{stt.model_name} {stt.device}/{stt.compute_type} beam={settings.beam_size}: "
        f"loaded in {time.perf_counter() - t0:.1f} s"
    )
    options = options_for(settings, language, prompt, _words(hotwords))
    for file in files:
        audio = decode_file(file)
        stt.transcribe(audio, options)  # warm-up
        times = []
        text = ""
        for _ in range(runs):
            result = stt.transcribe(audio, options)
            times.append(result.inference_ms)
            text = result.text
        duration = len(audio) / 16000
        mean = statistics.mean(times)
        typer.echo(
            f"{file.name}: audio {duration:.2f} s, inference mean {mean:.0f} ms (min {min(times):.0f}), "
            f"RTF {mean / 1000 / max(duration, 1e-6):.2f} | {text}"
        )


@app.command()
def stream(
    file: Path,
    url: Annotated[str, typer.Option(help="the service's stream URL")] = "ws://127.0.0.1:8096/v1/stream",
    frame_ms: Annotated[int, typer.Option(min=10, max=1000)] = 40,
    realtime: Annotated[bool, typer.Option(help="pace frames like a microphone")] = True,
    tail_ms: Annotated[int, typer.Option(help="silence appended after the clip")] = 1200,
    language: LanguageOpt = None,
    prompt: Annotated[str | None, typer.Option()] = None,
    hotwords: HotwordsOpt = None,
    api_key: Annotated[str | None, typer.Option(envvar="GRIDWRIGHT_VOICE_API_KEY")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="print every event as JSON")] = False,
) -> None:
    """Stream a file to a running service in PCM frames and report events and latency."""
    from gridwright_voice.audio import decode_file
    from gridwright_voice.client import stream_audio

    audio = decode_file(file)
    report = asyncio.run(
        stream_audio(
            url,
            audio,
            frame_ms=frame_ms,
            realtime=realtime,
            tail_ms=tail_ms,
            language=language,
            prompt=prompt,
            hotwords=_words(hotwords),
            api_key=api_key,
        )
    )
    for r in report.events:
        if as_json:
            typer.echo(json.dumps({"at_ms": round(r.at_s * 1000), **r.event}, ensure_ascii=False))
        else:
            fields = {k: v for k, v in r.event.items() if k != "type"}
            typer.echo(f"{r.at_s * 1000:8.0f} ms  {r.event.get('type'):<12} {json.dumps(fields, ensure_ascii=False)}")
    latencies = report.latency_from_speech_end_ms()
    if latencies:
        label = "speech end -> final" if realtime else "last frame sent -> final"
        typer.echo(f"{label}: {', '.join(f'{v} ms' for v in latencies)}")
    if not report.finals():
        raise typer.Exit(1)


def main() -> None:  # pragma: no cover
    sys.exit(app())


if __name__ == "__main__":  # pragma: no cover
    main()
