"""``der_impact``: a scenario with PV, batteries or generators compared with the base case (what-if).

The comparison itself is the runner's what-if; this folder holds what is specific to DER: the verified
recommendations when PV causes overvoltage.
"""

from gridwright_study.studies.der_impact.pv_limits import pv_limit_search

__all__ = ["pv_limit_search"]
