"""``powerflow``: voltages, loading, losses and limit violations at each load level.

Every request starts with these solves (``studies.runner``), and a what-if compares them before and after its edits;
the helpers that turn solves into result figures live here.
"""

from gridwright_study.studies.powerflow.metrics import delta, node_load_kw, worst

__all__ = ["delta", "node_load_kw", "worst"]
