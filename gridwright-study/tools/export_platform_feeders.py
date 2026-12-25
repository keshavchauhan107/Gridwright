"""Export platform feeders as study inputs (network + referenced equipment).

Runs with the **backend's** environment, because it reads the sealed workspace with the platform's own code:

    ~/.venvs/gridwright/Scripts/python.exe tools/export_platform_feeders.py \
        ../backend/var/workspace.nahb var/platform --limit 20

Writes ``<out>/<feeder>.json`` = ``{"network": ..., "equipment": [...]}`` and ``<out>/index.json``. The output is real
utility data: it stays under ``var/`` (git-ignored). Keys are read by the platform's keyring and never printed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--limit", type=int, default=0, help="0 = all feeders")
    parser.add_argument("--min-loads", type=int, default=1)
    parser.add_argument("--keys", type=Path, default=None, help="nahb key file (default: backend/secrets)")
    args = parser.parse_args()

    backend = Path(__file__).resolve().parents[2] / "backend"
    os.environ.setdefault("GRIDWRIGHT_NAHB_KEYS_FILE", str(args.keys or backend / "secrets" / "nahb_keys.txt"))
    from gridwright.formats.nahb.codec import read_nahb, referenced_equipment
    from gridwright.formats.nahb.crypto import default_keyring

    doc = read_nahb(args.workspace, keyring=default_keyring())
    args.out.mkdir(parents=True, exist_ok=True)
    index = []
    nets = [n for n in doc.networks if len(n.loads) >= args.min_loads]
    nets.sort(key=lambda n: (len(n.sections), n.feeder_code))
    if args.limit:
        step = max(1, len(nets) // args.limit)
        nets = nets[::step][: args.limit]
    for net in nets:
        keys = referenced_equipment([net])
        items = [e.model_dump(mode="json", exclude={"raw"}) for e in doc.equipment.items if e.key in keys]
        payload = {"network": net.model_dump(mode="json"), "equipment": items}
        (args.out / f"{net.feeder_code}.json").write_text(json.dumps(payload), encoding="utf-8")
        index.append(
            {"feeder": net.feeder_code, "sections": len(net.sections), "loads": len(net.loads), "equipment": len(items)}
        )
    (args.out / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    print(f"exported {len(index)} of {len(doc.networks)} feeders to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
