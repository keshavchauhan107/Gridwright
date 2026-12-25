"""Study types, one folder each (named as the study id), and the runner that dispatches to them."""

from gridwright_study.studies.runner import Outcome, run

__all__ = ["Outcome", "run"]
