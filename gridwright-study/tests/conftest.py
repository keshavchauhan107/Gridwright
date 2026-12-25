from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "small_feeder.json"


@pytest.fixture
def small() -> dict:
    """{"network": ..., "equipment": [...]} of the synthetic 11 kV test feeder (fresh copy per test)."""
    return copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))


@pytest.fixture(autouse=True)
def _results_dir(tmp_path, monkeypatch):
    """Every test gets its own result store."""
    monkeypatch.setenv("GRIDWRIGHT_STUDY_RESULTS_DIR", str(tmp_path / "results"))
    from gridwright_study.config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
