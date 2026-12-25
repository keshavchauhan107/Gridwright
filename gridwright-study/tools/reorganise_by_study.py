"""One-off: arrange src/gridwright_study by study type (2026-12-12). Kept for the record; running it again does nothing.

src/gridwright_study/core/                 shared machinery (feeder, export, engine, scenario, violations, overlay...)
src/gridwright_study/studies/<study_type>/ one folder per study type, named exactly as the study id
src/gridwright_study/studies/runner.py     the request runner (base solves, what-if comparison, dispatch)
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "src" / "gridwright_study"

CORE = ["engine", "export", "feeder", "netedit", "overlay", "scenario", "timeseries", "violations"]
STUDY = {  # old module -> (study folder, module name inside it)
    "protection": ("protection_adequacy", "protection"),
    "placement": ("capacitor_placement", "placement"),
    "hosting": ("hosting_capacity", "hosting"),
    "bess": ("bess_siting", "bess"),
    "energy": ("losses_energy", "energy"),
    "contingency": ("contingency_n1", "contingency"),
    "regulation": ("voltage_regulation", "regulation"),
    "unbalance": ("unbalance", "unbalance"),
}
DOC = {
    "protection_adequacy": "Fault duty and reach of breakers, reclosers and fuses (docs/studies/protection-adequacy.md).",
    "capacitor_placement": "Capacitor bank locations and sizes (docs/studies/capacitor-placement.md).",
    "hosting_capacity": "How much PV each node can take (docs/studies/hosting-capacity.md).",
    "bess_siting": "Battery sites, containers and 24-hour schedules (docs/studies/bess-siting.md).",
    "losses_energy": "Energy delivered and lost over a day (docs/studies/losses-energy.md).",
    "contingency_n1": "Outages, lost load and tie-switch restoration (docs/studies/contingency-n1.md).",
    "voltage_regulation": "Regulator and capacitor controls over a day, and CVR.",
    "unbalance": "Voltage unbalance factor and phase rebalancing.",
}


def main() -> int:
    if (PKG / "core").exists():
        print("already reorganised")
        return 0
    (PKG / "core").mkdir()
    (PKG / "core" / "__init__.py").write_text(
        '"""Shared study machinery: the feeder model, the OpenDSS export and engine, scenarios, limits, overlays."""\n',
        encoding="utf-8",
    )
    for m in CORE:
        shutil.move(PKG / f"{m}.py", PKG / "core" / f"{m}.py")
    studies = PKG / "studies"
    studies.mkdir()
    shutil.move(PKG / "studies.py", studies / "runner.py")
    for old, (folder, mod) in STUDY.items():
        (studies / folder).mkdir()
        shutil.move(PKG / f"{old}.py", studies / folder / f"{mod}.py")
        (studies / folder / "__init__.py").write_text(
            f'"""``{folder}``: {DOC[folder]}"""\n\nfrom gridwright_study.studies.{folder}.{mod} import run\n\n__all__ = ["run"]\n',
            encoding="utf-8",
        )
    (studies / "__init__.py").write_text(
        '"""Study types, one folder each (named as the study id), and the runner that dispatches to them."""\n\n'
        'from gridwright_study.studies.runner import Outcome, run\n\n__all__ = ["Outcome", "run"]\n',
        encoding="utf-8",
    )

    core_re = re.compile(r"\bgridwright_study\.(" + "|".join(CORE) + r")\b")
    files = list(PKG.rglob("*.py")) + list((ROOT / "tests").rglob("*.py")) + list((ROOT / "tools").glob("*.py"))
    for f in files:
        if f.name == Path(__file__).name:
            continue
        s = f.read_text(encoding="utf-8")
        new = core_re.sub(lambda m: f"gridwright_study.core.{m.group(1)}", s)
        new = new.replace(
            "from gridwright_study import bess, contingency, energy, hosting, placement, protection, regulation, unbalance",
            "\n    ".join(f"from gridwright_study.studies.{folder} import {mod}" for folder, mod in sorted(STUDY.values())),
        )
        new = new.replace("from gridwright_study import bess\n", "from gridwright_study.studies.bess_siting import bess\n")
        if new != s:
            f.write_text(new, encoding="utf-8")
            print("updated", f.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
