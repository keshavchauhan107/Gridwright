"""Write the JSON Schema of the scene request: ``uv run python tools/contracts.py``.

``tests/test_contract.py`` fails when the file does not match the model.
"""

from __future__ import annotations

import json
from pathlib import Path

from gridwright_3d.model import SceneRequest

FILE = Path(__file__).resolve().parents[1] / "docs" / "contracts" / "scene-request.schema.json"


def content() -> str:
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", **SceneRequest.model_json_schema()}
    return json.dumps(schema, indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    FILE.write_text(content(), encoding="utf-8", newline="\n")
    print(f"Wrote {FILE}")
