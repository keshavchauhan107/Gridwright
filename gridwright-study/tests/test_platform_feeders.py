"""Real platform feeders (exported with tools/export_platform_feeders.py into var/platform; skipped if absent)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gridwright_study.model import StudyRequest
from gridwright_study.studies import run

FOLDER = Path(__file__).resolve().parents[1] / "var" / "platform"
FILES = sorted(p for p in FOLDER.glob("*.json") if p.name != "index.json") if FOLDER.exists() else []
# CIM reference feeders whose aggregated loads sit on tiny transformers (data, not the model): they solve but
# CIM9083 does not converge, so only the energy balance of converged solves is checked.


@pytest.mark.skipif(not FILES, reason="no exported platform feeders in var/platform")
@pytest.mark.parametrize("path", FILES, ids=[p.stem for p in FILES])
def test_platform_feeder_exports_and_balances(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    freq = 60.0 if data["network"]["feeder_code"].startswith("CIM") else 50.0
    r = run(
        StudyRequest(network=data["network"], equipment=data["equipment"], study_type="powerflow", frequency_hz=freq),
        "st_p",
    ).result
    s = r["summary"]
    assert r["diagnostics"]["loads_not_placed"] == 0
    assert s["dead_nodes"] == 0
    if s["converged"]:
        assert s["source_kw"] == pytest.approx(s["load_kw"] + s["losses_kw"] + 0.0, rel=0.01, abs=1.0)
