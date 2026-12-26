"""Write the made-up utility network the backend's tests use: ``uv run python tools/backend_fixture.py``.

The backend does not know this package. Its tests load the result of the BDGD importer from a file instead, and
``tests/test_bdgd.py`` fails when that file is out of date.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from gridwright.formats.nahb import NahbDocument  # noqa: E402
from tests.fixtures import bdgd_tables  # noqa: E402

from gridwright_etl.sources.bdgd import import_bdgd  # noqa: E402

TARGET = ROOT.parent / "backend" / "tests" / "fixtures" / "utility_network.json"


def content() -> str:
    result = import_bdgd(bdgd_tables.source(), ["RVS"])
    document = NahbDocument(
        hierarchy=result.hierarchy, networks=result.networks, equipment=result.library, grid=result.grid
    )
    data = {
        "document": document.model_dump(mode="json", exclude_defaults=True),
        "report": result.report.model_dump(mode="json"),
    }
    return json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n"


if __name__ == "__main__":
    TARGET.write_text(content(), encoding="utf-8", newline="\n")
    print(f"Wrote {TARGET}")
