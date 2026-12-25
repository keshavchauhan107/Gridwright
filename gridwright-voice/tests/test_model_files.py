"""Model files come from the local cache without the hub, and from the hub only when they are missing.

A fake stands in for ``faster_whisper.utils.download_model`` so nothing is downloaded and every call it would have
made is visible: ``local_files_only=True`` reads the cache, anything else is a network request.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from gridwright_voice.config import ModelChoice
from gridwright_voice.errors import EngineUnavailable
from gridwright_voice.stt import (
    MODEL_FILES,
    FasterWhisperStt,
    ModelFiles,
    locate_model,
    pull_model,
    resolve_model_files,
)
from synth import make_settings


class FakeHub:
    """``download_model`` with a cache under ``root``: offline calls only see what ``snapshot`` put there."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.calls: list[dict[str, Any]] = []

    def snapshot_dir(self, name: str) -> Path:
        return self.root / f"models--Systran--faster-whisper-{name}" / "snapshots" / "abc123"

    def snapshot(self, name: str, files: tuple[str, ...] = MODEL_FILES) -> Path:
        d = self.snapshot_dir(name)
        d.mkdir(parents=True, exist_ok=True)
        for f in files:
            (d / f).write_bytes(b"x")
        return d

    def __call__(self, name: str, local_files_only: bool = False, cache_dir: str | None = None, **_: Any) -> str:
        self.calls.append({"name": name, "local_files_only": local_files_only, "cache_dir": cache_dir})
        if local_files_only:
            if not self.snapshot_dir(name).is_dir():
                raise FileNotFoundError(f"{name} is not in the cache")  # the hub raises LocalEntryNotFoundError
            return str(self.snapshot_dir(name))
        return str(self.snapshot(name))  # "downloaded": every file is there afterwards


def test_cached_model_is_found_without_the_hub(tmp_path: Path) -> None:
    hub = FakeHub(tmp_path)
    snapshot = hub.snapshot("base")
    assert resolve_model_files("base", tmp_path, download=hub) == ModelFiles(str(snapshot), "cache")
    assert hub.calls == [{"name": "base", "local_files_only": True, "cache_dir": str(tmp_path)}]


def test_missing_model_is_downloaded_after_one_look_at_the_cache(tmp_path: Path) -> None:
    models_dir = tmp_path / "models"
    hub = FakeHub(models_dir)
    assert locate_model("tiny", models_dir, download=hub) is None
    files = resolve_model_files("tiny", models_dir, download=hub)
    assert files == ModelFiles(str(hub.snapshot_dir("tiny")), "download")
    assert [c["local_files_only"] for c in hub.calls] == [True, True, False]
    assert models_dir.is_dir()


def test_an_interrupted_download_does_not_count_as_cached(tmp_path: Path) -> None:
    hub = FakeHub(tmp_path)
    hub.snapshot("small", files=("config.json", "tokenizer.json"))  # no model.bin
    assert locate_model("small", tmp_path, download=hub) is None
    assert resolve_model_files("small", tmp_path, download=hub).source == "download"
    assert (hub.snapshot_dir("small") / "model.bin").is_file()


def test_a_model_directory_is_used_as_is(tmp_path: Path) -> None:
    hub = FakeHub(tmp_path)
    assert resolve_model_files(str(tmp_path), tmp_path, download=hub) == ModelFiles(str(tmp_path), "path")
    assert hub.calls == []


def test_pull_always_asks_the_hub(tmp_path: Path) -> None:
    hub = FakeHub(tmp_path)
    hub.snapshot("base")
    assert pull_model("base", tmp_path, download=hub) == str(hub.snapshot_dir("base"))
    assert hub.calls == [{"name": "base", "local_files_only": False, "cache_dir": str(tmp_path)}]


def test_load_hands_whisper_the_local_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    faster_whisper = pytest.importorskip("faster_whisper")
    hub = FakeHub(tmp_path)
    snapshot = hub.snapshot("base")
    monkeypatch.setattr("faster_whisper.utils.download_model", hub)
    created: list[dict[str, Any]] = []

    class FakeWhisperModel:
        def __init__(self, path: str, **kwargs: Any) -> None:
            created.append({"path": path, **kwargs})

    monkeypatch.setattr(faster_whisper, "WhisperModel", FakeWhisperModel)
    stt = FasterWhisperStt(make_settings(models_dir=tmp_path), ModelChoice("base", "cpu", "int8"))
    stt.load()
    assert stt.loaded
    assert stt.model_files == ModelFiles(str(snapshot), "cache")
    assert created[0]["path"] == str(snapshot)
    assert "download_root" not in created[0]  # the lookup is ours; WhisperModel's would ask the hub
    assert hub.calls == [{"name": "base", "local_files_only": True, "cache_dir": str(tmp_path)}]


def test_load_reports_a_failed_download_as_engine_unavailable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("faster_whisper")

    def offline(name: str, **_: Any) -> str:
        raise OSError(f"no network for {name}")

    monkeypatch.setattr("faster_whisper.utils.download_model", offline)
    stt = FasterWhisperStt(make_settings(models_dir=tmp_path), ModelChoice("base", "cpu", "int8"))
    with pytest.raises(EngineUnavailable, match=r"Could not load model 'base'.*no network"):
        stt.load()
    assert not stt.loaded
