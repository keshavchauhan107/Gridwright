"""A made-up 13.8 kV overhead utility with a high-voltage grid, low voltage and poles.

``utility_network.json`` is what the BDGD importer of ``gridwright-etl`` makes of its made-up test tables; write it
again with ``python tools/backend_fixture.py`` there.
"""

from __future__ import annotations

import json
from pathlib import Path

from gridwright.formats.nahb import NahbDocument
from gridwright.importers.report import ImportReport


def utility_network() -> tuple[NahbDocument, ImportReport]:
    data = json.loads(Path(__file__).with_name("utility_network.json").read_text(encoding="utf-8"))
    return NahbDocument.model_validate(data["document"]), ImportReport.model_validate(data["report"])
