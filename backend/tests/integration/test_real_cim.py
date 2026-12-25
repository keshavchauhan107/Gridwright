"""Import of the real CIM training data (training data/CIM, 65 feeders); skipped when it is absent."""

from __future__ import annotations

import pytest

from gridwright.importers.cim import import_cim
from gridwright.rules.base import RuleContext, RuleParams
from gridwright.rules.engine import validate
from tests.conftest import TRAINING_DATA_DIR

REAL_CIM = TRAINING_DATA_DIR / "CIM"


@pytest.mark.skipif(not (REAL_CIM / "combined.csv").is_file(), reason="CIM training data not present")
def test_real_cim_export() -> None:
    result = import_cim(REAL_CIM)
    assert len(result.networks) == 65 and result.report.counts["loads"] == 6851
    assert {f.voltage_kv for f in result.hierarchy.feeders} == {17.28, 4.16}
    feeders = {f.code: f for f in result.hierarchy.feeders}
    for net in result.networks:
        feeder = feeders[net.feeder_code]
        ctx = RuleContext(
            net=net, library=result.library, feeder=feeder, params=RuleParams(nominal_kv=feeder.voltage_kv)
        )
        report = validate(
            ctx, ["TOPO-001", "TOPO-002", "TOPO-004", "CIM-001", "CIM-006", "PROT-001", "NAME-001"]
        )
        assert report.findings == [], (net.feeder_code, report.findings[:3])
