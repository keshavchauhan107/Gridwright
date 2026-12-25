"""Rule checks on a read diagram: engineering sanity, for the human review that perfect accuracy still needs.

Nothing here changes the network; every finding is an ``Issue`` in the report, so a reviewer knows where to look:

* ``label_mismatch``  the written designation names another kind of equipment than the symbol was read as
                      (``DT-4`` on a breaker; look-alikes such as breaker/recloser are left to the vote)
* ``rating_mismatch`` a rating that does not fit the symbol (kVAr on a transformer, a kV ratio on a switch)
* ``missing_rating``  a transformer or capacitor without its size (the network gets no rating)
* ``duplicate_name``  two pieces of equipment with the same designation
* ``no_source``       nothing feeds the drawing
"""

from __future__ import annotations

from collections import defaultdict

from gridwright_vision import catalogue
from gridwright_vision.diagram import Diagram, Issue
from gridwright_vision.labels import family, keyword_class

_RATING_OWNERS = {
    "kvar": {"capacitor"},
    "kv_ratio": {"transformer", "voltage_transformer", "current_transformer", "source"},
    "cross_section_mm2": {"cable", "overhead_line"},
}
_NEEDS = {"transformer": ("kva",), "capacitor": ("kvar",)}


def check(d: Diagram) -> list[Issue]:
    issues: list[Issue] = []
    names: dict[str, list[str]] = defaultdict(list)
    for c in d.components:
        sym = catalogue.get(c.cls)
        if sym is None:
            continue
        kw = keyword_class(c.name or "") or keyword_class(c.text)
        if kw and not family(kw, c.cls) and catalogue.SYMBOLS[kw].model != "bus":
            issues.append(Issue("label_mismatch", f"{c.id}: read as {c.cls} but labelled {c.name or c.text!r}, "
                                f"which names a {kw}", refs=[c.id], severity="warning"))  # fmt: skip
        for key, owners in _RATING_OWNERS.items():
            if key in c.ratings and c.cls not in owners:
                issues.append(Issue("rating_mismatch", f"{c.id}: {c.cls} carries a {key} rating ({c.ratings[key]})",
                                    refs=[c.id], severity="warning"))  # fmt: skip
        for key in _NEEDS.get(c.cls, ()):
            if key not in c.ratings:
                issues.append(Issue("missing_rating", f"{c.id}: {c.cls} {c.name or ''} has no {key} written".strip(),
                                    refs=[c.id], severity="info"))  # fmt: skip
        if c.name and sym.model != "none":
            names[" ".join(c.name.upper().split())].append(c.id)
    for name, ids in names.items():
        if len(ids) > 1:
            issues.append(Issue("duplicate_name", f"{len(ids)} elements are labelled {name}: {', '.join(ids)}",
                                refs=ids, severity="warning"))  # fmt: skip
    if not any(c.cls == "source" for c in d.components) and not any(n.is_busbar for n in d.nets):
        issues.append(Issue("no_source", "no source or busbar was read; the feeder head is a guess", severity="warning"))
    return issues
