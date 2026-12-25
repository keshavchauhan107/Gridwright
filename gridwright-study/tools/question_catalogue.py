"""Builds ``docs/what-if-question-catalogue.xlsx``: every kind of question the Gridwright Study service answers, which
study type(s) answer it, the tool call the agent makes, and how the answer is shown (map overlay, markers, chat card,
findings panel, legend table, charts).

Run with the backend venv (it checks each question against the app's built-in planner and each scenario against the
scenario contract)::

    ~/.venvs/gridwright/Scripts/python.exe tools/question_catalogue.py

Example ids (CB-13664, HTC-2192, ...) and figures come from feeder RVSD-11KV-013272 (Meadow View area); use your
own feeder's names. Figures in "Example result" were measured on 2026-12-13 with the service defaults.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "what-if-question-catalogue.xlsx"
sys.path.insert(0, str(ROOT.parent / "backend" / "src"))
try:
    from gridwright.agents.rules_planner import _study_intent  # the app's built-in (no-AI) study rule
except Exception:  # pragma: no cover - the generator still works without the backend
    _study_intent = None

FEEDER = "RVSD-11KV-013272"
PLACE = "Meadow View"

# --------------------------------------------------------------------------------------------- per study type facts
# Visualisation and behaviour of each study type, from the code (overlay.LEGENDS, genui cards) and real runs.
STUDY: dict[str, dict[str, str]] = {
    "powerflow": {
        "title": "Power flow (limits now)",
        "answers": "Is the feeder within voltage and loading limits now? Losses, worst points.",
        "method": "Snapshot power flow at each load level (default peak 1.0; 0.1 = light load).",
        "overlay": "voltage: nodes and sections coloured by pu (red below 0.95, grey at 1.0, blue above 1.05). "
        "loading: sections and distribution transformers coloured by % of rating (green < 50, amber 80, red >= 100).",
        "markers": "'worst' markers at the lowest-voltage node ('lowest 0.971 pu') and the most loaded element "
        "('74% loaded').",
        "card": "Power flow card: metrics (lowest/highest voltage, max line loading, losses kW, violations) with "
        "ok/bad tones; buttons 'Map: voltage', 'Map: loading'.",
        "other": "Findings panel lists STUDY-PF violations (click = fly to the element). Legend top-left with "
        "overlay chips and load-level chips.",
        "rules": "STUDY-PF-001 undervoltage < 0.95 pu, -002 overvoltage > 1.05 pu, -003 line > 100 %, -004 DT > 100 %, "
        "-005 not converged, -006 VUF > 2 %",
        "apply": "No recommendation.",
        "assumptions": "Missing impedances, transformer data and source strength come from defaults/assumptions.yaml "
        "and are listed in the result.",
        "runtime": "0.1 s",
        "example": "Lowest 0.971 pu, highest line 74 %, losses 68.6 kW (1.48 %), 4,624 kW load, 0 violations.",
    },
    "load_growth": {
        "title": "Load growth",
        "answers": "At which growth does each limit bind? What happens at +x %?",
        "method": "Sweep of loadmult (default 1.0-2.0 in 0.1 steps; options.factors), one solve per factor.",
        "overlay": "loading (and voltage) at the first factor with a violation; delta_voltage / delta_loading versus "
        "today (diverging: red = worse).",
        "markers": "'worst' markers at the worst node / element at that factor.",
        "card": "Load growth card: metrics + bar chart 'Lowest voltage as load grows' (x1.0 ... x2.0 against the "
        "0.95 pu limit) + the first factor each rule binds.",
        "other": "Findings panel: violations at the binding factor.",
        "rules": "STUDY-PF-001..004 at each factor",
        "apply": "No (load growth is a planning assumption, not a network change).",
        "assumptions": "Uniform growth of every load unless a target (zone, consumer class, node) is given.",
        "runtime": "0.3 s",
        "example": "RVSD: no limit binds up to x1.2; +20 % overloads two distribution transformers.",
    },
    "der_impact": {
        "title": "DER impact (what-if PV / battery / generator)",
        "answers": "What does a new PV, battery or generator do to voltage, loading, losses and reverse flow?",
        "method": "Scenario solved at peak (1.0) and light load (0.1); compared with today; PV limit search "
        "(volt-var, export limit) when it causes problems.",
        "overlay": "delta_voltage (change in pu, blue = up, red = down) and delta_loading (change in % points); "
        "voltage / loading of the scenario; level chips 1.0 and 0.1.",
        "markers": "'connection' marker where the DER connects ('1000 kW PV at <node>'); 'violation_new' markers "
        "(e.g. 'Reverse power flow').",
        "card": "What-if card: metrics, today / scenario / change table, light-load callout (highest voltage and "
        "reverse flow at 10 % load), new violations, verified recommendations with 'Try' buttons.",
        "other": "Findings panel shows only the NEW violations of the scenario.",
        "rules": "STUDY-PF-001..004 (new ones), STUDY-DER-002 reverse flow at the head or through a regulator",
        "apply": "No for PV/battery/generator (no DER device type in the network model yet).",
        "assumptions": "PV kVA = 1.1 x kW, unity pf, irradiance 1 at peak; place names are geocoded to the nearest "
        "node.",
        "runtime": "0.4 s",
        "example": f"1 MW PV near {PLACE}: losses 68.6 -> 62.6 kW, 516 kW reverse flow at light load.",
    },
    "hosting_capacity": {
        "title": "PV hosting capacity",
        "answers": "How much PV can each node (or the feeder) take before a limit binds?",
        "method": "Bisection on PV size per node at light and peak load, real solves; binding limit recorded.",
        "overlay": "hosting_kw: nodes coloured by kW they can host (red = little, green = a lot).",
        "markers": "Lowest and highest hosting nodes labelled.",
        "card": "Hosting card: metrics (nodes tested, lowest / median / highest kW), 'Limits reached first' "
        "callout, table of nodes (lowest first).",
        "other": "Legend table: rows fly to the node.",
        "rules": "STUDY-DER-001 hosting limit reached (reported per node)",
        "apply": "Recommendation 'Connect large PV at <node>' (add_der) - try it as a what-if; not appliable.",
        "assumptions": "Limits: overvoltage 1.05 pu, loading 100 %, reverse flow; step and nodes from options.",
        "runtime": "11 s (20 nodes)",
        "example": "4,350 - 9,600 kW per node, median 5,125 kW; line loading binds first.",
    },
    "capacitor_placement": {
        "title": "Capacitor placement",
        "answers": "Where should capacitor banks go, how big, and what do they do to losses and voltage?",
        "method": "80 sampled candidates x bank sizes x load levels, greedy + local search; switched banks when "
        "fixed ones overcompensate at light load; verified by a solve.",
        "overlay": "placements: proposed banks (kvar); delta_voltage / delta_loading after the banks.",
        "markers": "'placement' markers with the bank size ('600 kvar').",
        "card": "Capacitor card: metrics (banks, kvar, losses before -> after, lowest voltage before -> after), "
        "table of banks, recommendation with 'Apply 1 to the network' button.",
        "other": "Legend table with the banks (row = fly to node).",
        "rules": "- (recommendation)",
        "apply": "Yes: add_capacitor becomes a new short section + shunt capacitor device after approval (undoable).",
        "assumptions": "Bank sizes 150/300/450/600 kvar; objective auto (voltage first if the feeder is below "
        "0.95 pu, else losses).",
        "runtime": "9.6 s",
        "example": "One 600 kvar bank: losses 68.6 -> 67.9 kW, lowest voltage 0.971 -> 0.974 pu.",
    },
    "protection_adequacy": {
        "title": "Protection adequacy (fault duty and reach)",
        "answers": "Are breakers, reclosers and fuses rated for the fault current, and do they see faults at the end "
        "of their zone?",
        "method": "OpenDSS fault study (sequence impedances per bus): 3-phase / line-line / line-ground fault "
        "currents vs interrupting rating; reach vs pickup; sections no device clears; rating-based coordination.",
        "overlay": "fault_margin: devices coloured by margin % (red < 0 = under-rated, amber < 20 %, green); "
        "fault_current: nodes coloured by fault kA.",
        "markers": "'failing_device' markers ('CB-13664: margin 10%').",
        "card": "Protection card: metrics (devices, fail fault duty, miss zone-end faults, sections not cleared, "
        "max fault kA), callout with ratings assumed / implausible, device table (worst first).",
        "other": "Findings panel: STUDY-SC findings; legend table of devices.",
        "rules": "STUDY-SC-001 duty (margin < 20 %), -002 reach (Isc_min < 1.5 x pickup, fuse 2 x), -003 section not "
        "cleared, -004 miscoordination",
        "apply": "No automatic edit (replacing a device is a manual decision).",
        "assumptions": "Missing ratings: breaker 25 kA, recloser 12.5 kA, fuse 8 kA; pickups 1.5 x peak load; fault "
        "resistance 20 ohm. CYME ratings below 2 kA on MV are treated as data errors.",
        "runtime": "0.5 s",
        "example": "Head fault 26.3 kA; CB-13664 margin 10 %. 322 of 330 ratings are missing in the data, so most "
        "'fails' come from the 8 kA default fuse rating - fill the ratings before acting.",
    },
    "bess_siting": {
        "title": "BESS siting, containers and schedule",
        "answers": "Where, how many containers, and on what charge/discharge schedule do batteries cut the peak most?",
        "method": "24 hourly solves; candidates scored at the peak hour; MILP (PuLP + HiGHS) per container count "
        "with power, energy, state-of-charge and cycle limits; schedule verified by 24 solves.",
        "overlay": "placements: battery sites; loading / delta_loading / delta_voltage at the peak hour.",
        "markers": "'placement' markers ('3 x 500 kW / 1000 kWh').",
        "card": "Battery card: metrics (containers, sites, peak before -> after, reduction %), line chart 'Feeder "
        "head power over the day, and battery charge' (before, after, battery kW, SoC %), bar chart 'Peak "
        "reduction by number of containers', site table with discharge / charge hours.",
        "other": "Legend table of sites.",
        "rules": "STUDY-PF-* in hours where the schedule creates a new violation",
        "apply": "No (no battery device type yet); 'Try' runs it as a what-if.",
        "assumptions": "Container 500 kW / 1000 kWh, SoC 10-90 %, round-trip 88 %; typical daily load shape unless "
        "a profile is given.",
        "runtime": "6.5 s",
        "example": "3 containers (1.5 MW / 3 MWh) at one site: peak 4,692 -> 3,918 kW (-16.5 %).",
    },
    "losses_energy": {
        "title": "Energy losses over a day",
        "answers": "How much energy is lost per day / year, when, and in which sections?",
        "method": "24 hourly solves with the load shape; losses read per section.",
        "overlay": "losses: sections coloured by kWh/day lost.",
        "markers": "'worst' marker on the section that loses most ('79 kWh/day lost').",
        "card": "Losses card: metrics (energy delivered, lost, %, load factor), line chart 'Load and losses over the "
        "day', table of sections with the most losses.",
        "other": "Legend table (row = fly to section).",
        "rules": "-",
        "apply": "No recommendation (follow with capacitor_placement or reconductoring what-ifs).",
        "assumptions": "Typical daily load shape (load.daily_default) unless profiles are given; annual = daily x 365.",
        "runtime": "3.4 s",
        "example": "79,300 kWh/day delivered, 1,130 kWh/day lost (1.43 %), ~413 MWh/yr; peak at 18:00.",
    },
    "contingency_n1": {
        "title": "N-1 contingencies and restoration",
        "answers": "If a section or device trips, how much load is lost and which tie switch can restore it?",
        "method": "Peak snapshot per isolatable outage (grouped by the loads they cut); each normally-open tie closed "
        "in turn; backfeed checked for overloads and low voltage.",
        "overlay": "n1_unserved: sections coloured by kW left unserved if they trip.",
        "markers": "'violation_new' markers with the unserved kW ('4624 kW unserved').",
        "card": "N-1 card: metrics (outages tested, tie switches, restorable, leave load unserved), callout when the "
        "feeder has no tie, outage table (lost, best tie, restored, unserved, problems).",
        "other": "Findings panel: STUDY-REL-001 and backfeed overloads (STUDY-PF-003).",
        "rules": "STUDY-REL-001 unserved load with no backfeed, STUDY-PF-003 overload on the backfeed path",
        "apply": "No (an outage is a study condition).",
        "assumptions": "Switch states as stored; one outage at a time; ties to other feeders only if they are in the "
        "network.",
        "runtime": "5.8 s (40 outages)",
        "example": "40 outages, 1 tie, none restorable; worst BS-117143-1 leaves 4,624 kW unserved.",
    },
    "voltage_regulation": {
        "title": "Voltage regulation and CVR",
        "answers": "How do regulators and switched capacitors operate over a day, and how much does CVR save?",
        "method": "24 hourly solves keeping control state (tap changes, capacitor switchings); CVR: lowest source set "
        "point that keeps every hour within limits, with voltage-dependent loads (CVRwatts 0.8, CVRvars 3).",
        "overlay": "delta_voltage: change of voltage with the CVR set point; voltage / loading.",
        "markers": "Worst node at the CVR set point.",
        "card": "Regulation card: metrics (regulators, switched capacitors, tap operations/day, capacitor "
        "switchings/day, CVR saving), line chart 'Lowest voltage over the day' (today vs with CVR), CVR callout.",
        "other": "Findings panel: STUDY-REG-001/002.",
        "rules": "STUDY-REG-001 tap changes > 30/day, STUDY-REG-002 capacitor switchings > 4/day",
        "apply": "Yes: set_source (CVR set point) and set_control (vreg, band, capacitor on/off) after approval.",
        "assumptions": "Typical load shape; CVR factors from defaults.",
        "runtime": "12.9 s",
        "example": "No regulators; CVR to 0.98 pu saves 1,284 kWh/day (1.6 %) and 74 kW at peak, lowest 0.952 pu.",
    },
    "unbalance": {
        "title": "Phase unbalance and rebalancing",
        "answers": "How unbalanced are the phases, and which single-phase laterals should move to which phase?",
        "method": "IEC voltage unbalance factor V2/V1 per node, head phase currents; greedy lateral moves verified by "
        "rewriting the network and solving again.",
        "overlay": "unbalance: nodes and sections coloured by VUF % (green < 0.5, amber 1-2, red > 2).",
        "markers": "'placement' markers on laterals to move ('A -> C (73 kW)'); 'worst' VUF marker.",
        "card": "Unbalance card: metrics (worst VUF, head current unbalance, after moves, laterals to move), bar chart "
        "'Load per phase', table of moves, 'Apply' button.",
        "other": "Legend table (row = fly to lateral).",
        "rules": "STUDY-PF-006 VUF > 2 %",
        "apply": "Yes: set_phase rewrites the lateral's sections, devices and loads after approval.",
        "assumptions": "Phase of each load as stored; peak load.",
        "runtime": "1.0 s",
        "example": "Head current unbalance 8.6 % -> 0.2 % by moving 2 laterals (73 kW A->C, 56 kW B->C).",
    },
    "harmonics": {
        "title": "Harmonics (THD, IEEE 519, resonance)",
        "answers": "How much voltage distortion do non-linear loads and inverters cause, and is any capacitor near "
        "resonance?",
        "method": "Fault study for capacitor resonance h = sqrt(MVAsc/Mvar); spectra on loads; one harmonics solve "
        "per order 3-13; THD and single-harmonic % per node vs IEEE 519.",
        "overlay": "thd: nodes and sections coloured by THD % (green < 1.5, amber 3, red >= 5, dark red 8).",
        "markers": "'worst' marker on the most distorted node; 'failing_device' markers on banks near resonance.",
        "card": "Harmonics card: metrics (highest THD, nodes over THD limit, over single-harmonic limit, capacitors "
        "near resonance), IEEE 519 limits callout, table of most distorted nodes.",
        "other": "Findings panel: STUDY-PQ findings; legend table.",
        "rules": "STUDY-PQ-001 THD > 5 % MV / 8 % LV, -002 single harmonic > 3 % MV / 5 % LV, -003 capacitor resonance "
        "near 3/5/7/11/13",
        "apply": "No automatic edit (filters, detuning reactors, bank size are suggestions).",
        "assumptions": "Load spectrum 3rd 20 %, 5th 12 %, 7th 6 %, 9th 3 %, 11th 3 %, 13th 2 % x non-linear share per "
        "consumer class (domestic 0.4, commercial 0.5, industrial 0.3).",
        "runtime": "1.6 s",
        "example": "Highest THD 1.5 % (LV side), no node over the limits, no capacitors on the feeder.",
    },
    "reliability": {
        "title": "Reliability (SAIFI, SAIDI, CAIDI, ENS)",
        "answers": "How often and how long are supply points interrupted per year, and where would an extra fuse or "
        "recloser help most?",
        "method": "Analytic radial model: failure rate per km / unit, protection zones, isolation by the nearest "
        "switching device; greedy placement of fuses / reclosers.",
        "overlay": "interruptions: nodes and sections coloured by expected h/yr without supply (green < 1, amber 3, "
        "red >= 6).",
        "markers": "'placement' markers on proposed devices ('new fuse'); 'worst' node marker ('5.9 h/yr').",
        "card": "Reliability card: metrics (SAIFI, SAIDI, CAIDI, energy not supplied), bar chart 'SAIDI with the "
        "proposed protection' (today vs proposed), table of sections causing most customer-hours, 'Apply' button.",
        "other": "Legend table (row = fly to section).",
        "rules": "- (indices and recommendation)",
        "apply": "Yes: add_protection becomes a new fuse / recloser device at the start of the section after approval.",
        "assumptions": "Overhead 0.1 failures/km/yr (4 h repair), cable 0.05 (8 h), transformer 0.015/yr (10 h), "
        "switching device 0.005/yr; switching 1 h; per supply point (loads in the data), no backfeed.",
        "runtime": "1.9 s",
        "example": "SAIFI 0.44/yr, SAIDI 2.62 h/yr, CAIDI 5.9 h, ENS 6,006 kWh/yr; 2 fuses -> SAIDI 2.14 h/yr.",
    },
}


# Phases 6-10 (2026-12-13)
STUDY["reliability"]["answers"] += " Momentary interruptions (MAIFI), fuse-saving, per customer."
STUDY["reliability"]["assumptions"] += " Temporary faults 70 % of overhead failures; customers estimated from kVA."
STUDY["reliability"]["example"] = ("764 customers (estimated): SAIFI 0.37/yr, SAIDI 2.15 h/yr, MAIFI 0.006; 2 fuses -> "
                                   "SAIDI 1.83 h/yr, INR 90,920/yr for INR 50,000 (payback 0.5 yr).")
STUDY["der_impact"]["apply"] = ("Yes (phase 9): PV, battery and generator are device types; an add_der recommendation "
                                "becomes a short section with the device after approval.")
STUDY["bess_siting"]["apply"] = "Yes (phase 9): the battery sites become bess devices after approval."
STUDY["harmonics"]["assumptions"] = ("Spectrum per consumer class (domestic rectifiers, commercial mixed, industrial/"
                                     "agricultural six-pulse drives, EV chargers) x non-linear share, or a load's own "
                                     "spectrum (spectrum_by_load / harmonic_spectrum attribute).")
for k in ("capacitor_placement", "voltage_regulation", "bess_siting", "reliability", "unbalance"):
    STUDY[k]["apply"] += " Every priced recommendation carries yearly benefit, cost, payback and NPV."
STUDY.update({
    "protection_coordination": {
        "title": "Protection coordination (TCC)",
        "answers": "Do series fuses, relays and reclosers operate in the right order with enough margin (CTI)?",
        "method": "IEC/IEEE inverse relay curves, K/T fuse links, recloser A/D curves; operating times at the max and "
        "min fault at each downstream device; CTI 0.3 s relay-relay, 0.2 s fuse-relay, 75 % fuse-fuse; suggested "
        "time dials from the bottom up.",
        "overlay": "coordination: devices coloured by margin in s (red < 0 = miscoordinated, green > 0.2 s).",
        "markers": "'failing_device' markers on miscoordinated pairs.",
        "card": "Coordination card: metrics (pairs checked, miscoordinated, worst margin, after re-grading), callout "
        "on assumed curves, table of pairs (downstream, upstream, fault kA, times, margin, status).",
        "other": "Findings panel: STUDY-TCC; details carry curve points of the 5 worst pairs and suggested settings.",
        "rules": "STUDY-TCC-001 miscoordinated pair, STUDY-TCC-002 slower than 2 s at the minimum fault",
        "apply": "No automatic edit; suggested time dials are given (relay settings are not a network edit).",
        "assumptions": "Curves chosen from ratings (tcc_setting is 0/DEFAULT in the data): IEC SI TMS 0.1, K links, "
        "recloser A/D; options.settings gives real ones.",
        "runtime": "0.8 s",
        "example": "329 pairs, 7 miscoordinated (relay-relay with identical assumed settings); re-grading CB-19038 and "
        "CB-13664 fixes all 7.",
    },
    "arc_flash": {
        "title": "Arc flash (IEEE 1584-2018)",
        "answers": "How much incident energy would an arc release at each location, and which PPE is needed?",
        "method": "IEEE 1584-2018 VCB model: arcing current, clearing time from the coordination curves of the "
        "upstream device, incident energy and arc-flash boundary; NFPA 70E PPE category; 2-second rule.",
        "overlay": "arc_flash: nodes, sections and devices coloured by cal/cm² (green < 1.2, amber 4-8, red 25, dark "
        "red > 40).",
        "markers": "Worst locations.",
        "card": "Arc-flash card: metrics (worst incident energy, above 40, PPE 3+, 2-second rule), bar chart of "
        "locations by PPE category, table of the worst locations.",
        "other": "Findings panel: STUDY-AF.",
        "rules": "STUDY-AF-001 > 40 cal/cm² (no safe PPE), STUDY-AF-002 > 8 cal/cm² (PPE 3+)",
        "apply": "No (mitigation is faster protection or maintenance switching).",
        "assumptions": "Typical gaps / working distances per voltage class, VCB electrodes, assumed curves for "
        "clearing times, no motor or DER contribution.",
        "runtime": "0.9 s",
        "example": "Worst 10.0 cal/cm² (PPE 3) on a 415 V bus cleared by CB-19711 in 0.35 s; none above 40.",
    },
    "motor_starting": {
        "title": "Motor starting",
        "answers": "Can a motor of N kW start at a place without an unacceptable voltage dip, and which starter is "
        "needed?",
        "method": "Locked-rotor solve per starter (DOL, star-delta, autotransformer, soft, VFD); dip at the motor and "
        "at customers vs limits; OpenDSS dynamics (IndMach012, 0.5 ms step) for the acceleration.",
        "overlay": "voltage_dip: nodes and sections coloured by dip % during the start (green < 1, amber 3, red 15).",
        "markers": "Motor location.",
        "card": "Motor card: metrics (dip at motor, worst customer dip, starter needed, time to speed), line chart of "
        "bus voltage and speed during the start, callout if it may not start.",
        "other": "Findings panel: STUDY-MS.",
        "rules": "STUDY-MS-001 dip at the motor > 15 % or cannot accelerate, STUDY-MS-002 customer dip above the "
        "flicker limit (3/4/6 % by starts per hour)",
        "apply": "A starter is a recommendation in words; a starting capacitor option is an add_capacitor edit.",
        "assumptions": "Locked-rotor current 6 x rated at pf 0.2, torque 1.5 pu, pump (quadratic) load, H 0.5 s.",
        "runtime": "2-10 s (dynamics)",
        "example": "200 kW DOL on an LV node: 14.4 % at the motor, 14.5 % at neighbours -> VFD (1.5 %); 1 MW on 11 kV: "
        "3.6 %, DOL fine, 0.74 s to speed.",
    },
    "yearly_energy": {
        "title": "A year of energy (8760)",
        "answers": "Energy delivered and lost over a year, peak and when, hours outside voltage or loading limits, "
        "transformer ageing, DER energy.",
        "method": "Representative days (12 months x weekday/weekend x 24 h, weighted) or 8760 hourly solves when a "
        "yearly profile is given; IEEE C57.91 ageing proxy.",
        "overlay": "yearly_losses: sections coloured by MWh/yr lost.",
        "markers": "Worst section.",
        "card": "Year card: metrics (delivered, lost, peak, hours under voltage, hours overloaded), chart of energy by "
        "month (load and losses), callout on the method and profile.",
        "other": "Table of energy by month.",
        "rules": "-",
        "apply": "No.",
        "assumptions": "Monthly and weekend factors of a climate preset (india default, temperate), PV monthly yield, "
        "ambient temperatures, unless 8760 values are given.",
        "runtime": "2.6-5 s (33 s hourly)",
        "example": "25,757 MWh/yr, 366.6 MWh lost (1.42 %), peak 4,692 kW on a May weekday 18:00, 0 hours outside "
        "limits.",
    },
    "microgrid_island": {
        "title": "Microgrid / islanding",
        "answers": "Can the area below a switch or section run on its own DER during an outage, and how big must the "
        "battery be?",
        "method": "Hourly balance of island load vs PV/battery/generator over the outage; battery energy and power "
        "needed; island power flow at the worst hour with the battery (or generator) as grid-forming source.",
        "overlay": "island: island nodes coloured by voltage, the rest grey.",
        "markers": "Boundary (placement), DER (connection), lowest voltage (worst).",
        "card": "Island card: metrics (holds, island peak, battery needed, unserved), line chart of load, PV, battery "
        "and stored energy during the outage, reason when it does not hold.",
        "other": "Recommendation: a battery sized for the gap (applicable as a bess device).",
        "rules": "-",
        "apply": "Yes: the recommended battery becomes a bess device after approval.",
        "assumptions": "Clear-day PV, battery starts full (soc_max), grounding bank assumed at the island head, steady "
        "state only (no frequency or protection in island mode).",
        "runtime": "0.1 s",
        "example": "Below BS-162851-1 (1,592 kW peak) with 1 MW / 4 MWh battery + 500 kW PV: a 4 h outage fails; with "
        "the recommended 970 kW / 3,850 kWh more it holds.",
    },
})

ORDER = list(STUDY)

# How a scenario (what_if) is shown, whatever studies run on it: the today-vs-scenario comparison.
WHAT_IF = {
    "overlay": "delta_voltage (change in pu: blue = up, red = down) and delta_loading (change in % points: red = "
    "more loaded); voltage / loading of the changed network.",
    "markers": "'violation_new' markers on new problems; 'connection' marker for added DER; 'worst' markers.",
    "card": "What-if card: metrics, today / scenario / change table (lowest & highest voltage, max loading, losses, "
    "violations), new violations, 'Map: voltage change' button. With an engineering study, that study's own card "
    "follows (subtitle 'with <scenario>').",
    "other": "Findings panel shows only the violations the change creates (cleared ones are counted).",
    "rules": "STUDY-PF-001..006 new in the scenario",
    "apply": "Depends on the edit: see 'scenario operations' (switching, capacitor, conductor, transformer, source, "
    "controls, phase moves, protection can be applied; DER and load growth cannot).",
    "assumptions": "Edits apply to the in-memory circuit only; the stored network never changes until a "
    "recommendation is approved.",
    "runtime": "0.2 s",
}


def views(studies: list[str], tool: str) -> list[tuple[str, dict[str, str]]]:
    """What is shown for a question: a what-if adds the comparison view in place of the plain power flow."""
    out: list[tuple[str, dict[str, str]]] = []
    if "what_if" in tool and "der_impact" not in studies:
        out.append(("what-if", WHAT_IF))
    out += [(s, STUDY[s]) for s in studies if s in STUDY and not (s == "powerflow" and out)]
    return out


# --------------------------------------------------------------------------------------------- question helpers
def q(
    question: str,
    theme: str,
    studies: list[str],
    tool: str,
    answer: str,
    edits: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None,
    notes: str = "",
) -> dict[str, Any]:
    return {"question": question, "theme": theme, "studies": studies, "tool": tool, "answer": answer,
            "edits": edits, "options": options, "notes": notes}  # fmt: skip


AT = {"place": {"label": PLACE}}
PV1 = {"op": "add_der", "kind": "pv", "kw": 1000, "at": AT}
LOAD20 = {"op": "scale_load", "target": {"feeder": True}, "factor": 1.2}

QUESTIONS: dict[str, list[dict[str, Any]]] = {
    "powerflow": [
        q("Is this feeder within voltage and loading limits?", "Health check", ["powerflow"], "run_study",
          "Lowest / highest voltage (pu and node), most loaded line and DT, losses, list of violations."),
        q("Run an OpenDSS power flow study on this feeder.", "Health check", ["powerflow"], "run_study",
          "Same as above; the map turns to the voltage overlay."),
        q("What is the voltage drop to the tail end of the feeder?", "Voltage", ["powerflow"], "run_study",
          "Lowest voltage in pu and % drop from the source, with the node; voltage overlay shows the gradient."),
        q("Which distribution transformers are overloaded?", "Loading", ["powerflow"], "run_study",
          "STUDY-PF-004 findings with % loading per DT; loading overlay highlights them red."),
        q("Which sections are running above 80 % of their rating?", "Loading", ["powerflow"], "run_study",
          "Loading overlay (amber/red sections); the agent lists those over 80 %."),
        q("How much are the technical losses at peak?", "Losses", ["powerflow"], "run_study",
          "Losses kW and % of source power at the peak level."),
        q("Check the feeder at light load as well as peak.", "Load levels", ["powerflow"], "run_study",
          "Figures at 1.0 and 0.1; level chips switch the overlays.", options={"load_levels": [1.0, 0.1]},
          notes="The agent passes load_levels; the planner uses the default (peak)."),
        q("What happens if we close tie switch SW-7?", "Switching", ["powerflow"], "what_if",
          "Today vs after closing the tie: voltage, loading, losses, new violations.",
          edits=[{"op": "set_switch", "device": "switch:SW-7", "state": "closed"}]),
        q("What if we open switch SW-12 and transfer load to the next section?", "Switching", ["powerflow"], "what_if",
          "Load lost or transferred, new low voltages / overloads.",
          edits=[{"op": "set_switch", "device": "switch:SW-12", "state": "open"}]),
        q("What if we replace the conductor of section HTC-2192 with a bigger one?", "Reconductoring", ["powerflow"],
          "what_if", "Loading and voltage change along the feeder, losses saved.",
          edits=[{"op": "replace_conductor", "target": {"section": "HTC-2192"}, "equipment_id": "<library item>"}],
          notes="equipment_id must be an item of the equipment library."),
        q("What if transformer DT-1234 is upgraded to 400 kVA?", "Uprating", ["powerflow"], "what_if",
          "Loading of the DT before -> after, voltage on its LV side.",
          edits=[{"op": "replace_transformer", "device": "transformer:DT-1234", "equipment_id": "<400 kVA item>"}]),
        q("What if the substation bus voltage is raised to 1.02 pu?", "Source", ["powerflow"], "what_if",
          "Voltages everywhere shift; any overvoltage at light load is flagged.",
          edits=[{"op": "set_source", "pu": 1.02}]),
        q("What if the source fault level drops to 150 MVA?", "Source", ["powerflow"], "what_if",
          "Voltage drop and regulation with a weaker source.", edits=[{"op": "set_source", "mva_sc3": 150}]),
        q("What if section HTC-2192 is taken out of service?", "Outage", ["powerflow"], "what_if",
          "Load lost downstream (dead nodes), effect on the rest.",
          edits=[{"op": "disable_element", "section": "HTC-2192"}]),
        q("Add a 300 kvar capacitor at node N47 - what changes?", "Capacitor", ["powerflow"], "what_if",
          "Voltage rise and loss change of that one bank; light-load overvoltage check.",
          edits=[{"op": "add_capacitor", "at": {"node": "N47"}, "kvar": 300}]),
        q("A new 250 kVA commercial load will connect at the market - can the feeder take it?", "New load",
          ["powerflow"], "what_if", "Voltage and loading after the new load, violations it causes.",
          edits=[{"op": "add_load", "at": {"place": {"label": "the market"}}, "kva": 250, "pf": 0.9,
                  "consumer_class": "commercial"}]),
        q("Show me the loading overlay of the last study.", "Visualise", ["powerflow"], "show_study_overlay",
          "Map switches to the loading overlay of that study (no new solve)."),
    ],
    "load_growth": [
        q("What happens if load increases by 20 %?", "Growth", ["powerflow"], "what_if",
          "Today vs +20 %: lowest voltage, max loading, losses, new violations (e.g. 2 DTs overloaded).",
          edits=[LOAD20]),
        q("Increase load by 35 % - where do violations appear?", "Growth", ["powerflow"], "what_if",
          "New violations by rule with location; delta overlays show where it gets worse.",
          edits=[{"op": "scale_load", "target": {"feeder": True}, "factor": 1.35}]),
        q("How far can load grow before limits are reached?", "Headroom", ["load_growth"], "run_study",
          "First growth factor at which each limit binds; bar chart of lowest voltage per factor."),
        q("Run a load growth study from 100 % to 200 %.", "Headroom", ["load_growth"], "run_study",
          "Curve of lowest voltage / max loading per factor.", options={"factors": [1, 1.2, 1.4, 1.6, 1.8, 2]}),
        q("What if domestic load grows 15 % but commercial stays the same?", "Targeted growth", ["powerflow"],
          "what_if", "Effect of growth in one consumer class only.",
          edits=[{"op": "scale_load", "target": {"consumer_class": "Domestic"}, "factor": 1.15}]),
        q("What if load downstream of switch SW-12 doubles (new colony)?", "Targeted growth", ["powerflow"],
          "what_if", "Zone growth: voltage at the tail, loading of the trunk.",
          edits=[{"op": "scale_load", "target": {"zone": {"downstream_of": "SW-12"}}, "factor": 2.0}]),
        q("What if demand decreases by 10 % (efficiency programme)?", "Reduction", ["powerflow"], "what_if",
          "Losses saved, voltage improvement.",
          edits=[{"op": "scale_load", "target": {"feeder": True}, "factor": 0.9}]),
        q("In 5 years at 6 % growth per year, will the feeder be OK?", "Planning horizon", ["powerflow"], "what_if",
          "Agent converts 1.06^5 = 1.34 and runs +34 %.",
          edits=[{"op": "scale_load", "target": {"feeder": True}, "factor": 1.34}],
          notes="The AI agent does the compounding; the built-in planner needs the % stated."),
        q("Which DT overloads first as load grows?", "Headroom", ["load_growth"], "run_study",
          "First binding factor for STUDY-PF-004 and the DT id."),
        q("Add 50 EV chargers of 7 kW at the parking lot - what happens?", "New load", ["powerflow"], "what_if",
          "350 kW new load: voltage, loading, violations.",
          edits=[{"op": "add_load", "at": {"place": {"label": "the parking lot"}}, "kva": 385, "pf": 0.95}]),
    ],
    "der_impact": [
        q(f"What if I add PV generation of 1 MW at {PLACE}?", "PV", ["der_impact"], "what_if",
          "Peak and light-load comparison, reverse flow (516 kW at light load), losses, new violations, "
          "volt-var / export-limit recommendations.", edits=[PV1]),
        q(f"Connect 2 MW solar near {PLACE} with volt-var control - is it OK?", "PV", ["der_impact"], "what_if",
          "Same, with the inverter absorbing vars at high voltage.",
          edits=[{"op": "add_der", "kind": "pv", "kw": 2000, "at": AT, "control": {"mode": "volt_var"}}]),
        q("Add a 500 kW battery at node N47 discharging at peak.", "Battery", ["der_impact"], "what_if",
          "Peak loading relief, voltage support.",
          edits=[{"op": "add_der", "kind": "bess", "kw": 500, "kwh": 1000, "at": {"node": "N47"}}]),
        q("What if a 1 MW diesel generator runs at the hospital?", "Generator", ["der_impact"], "what_if",
          "Effect of local generation on flows and voltage.",
          edits=[{"op": "add_der", "kind": "generator", "kw": 1000, "at": {"place": {"label": "the hospital"}}}]),
        q("Will 1 MW of rooftop PV cause reverse power flow at the substation?", "Reverse flow", ["der_impact"],
          "what_if", "Reverse flow kW at light load (STUDY-DER-002).", edits=[PV1]),
        q("Does adding 3 MW PV at the tail cause overvoltage at noon?", "Overvoltage", ["der_impact"], "what_if",
          "Highest voltage at 10 % load; STUDY-PF-002 if above 1.05 pu.",
          edits=[{"op": "add_der", "kind": "pv", "kw": 3000, "at": {"node": "<tail node>"}}]),
        q("What if two PV plants of 1 MW are added at Meadow View and Riverside?", "Multiple DER",
          ["der_impact"], "what_if", "Combined effect of both plants.",
          edits=[PV1, {"op": "add_der", "kind": "pv", "kw": 1000, "at": {"place": {"label": "Riverside"}}}],
          notes="Two places in one question: the AI agent builds the two edits."),
        q("PV 1 MW at Meadow View plus 20 % load growth - net effect?", "PV + growth", ["der_impact"], "what_if",
          "Both edits in one scenario; comparison with today.", edits=[PV1, LOAD20]),
        q("What export limit should the 1 MW PV have to avoid overvoltage?", "Limits", ["der_impact"], "what_if",
          "Recommendation 'Limit PV export to N kW' found by a search on real solves.", edits=[PV1]),
        q("How much do losses change with 1 MW PV at Meadow View?", "Losses", ["der_impact"], "what_if",
          "Losses before -> after at peak (68.6 -> 62.6 kW).", edits=[PV1]),
        q("Add a 750 kW battery at Meadow View charging -300 kW at night.", "Battery", ["der_impact"], "what_if",
          "Negative kW = charging; loading and voltage in that state.",
          edits=[{"op": "add_der", "kind": "bess", "kw": -300, "kwh": 1500, "at": AT}]),
    ],
    "hosting_capacity": [
        q("How much PV can this feeder take?", "Hosting", ["hosting_capacity"], "run_study",
          "Lowest / median / highest kW per node and the limit that binds first."),
        q("What is the hosting capacity at node N47?", "Hosting", ["hosting_capacity"], "run_study",
          "kW at which each limit binds at N47.", options={"nodes": ["N47"]}),
        q("Where on this feeder can a 5 MW solar plant connect?", "Siting", ["hosting_capacity"], "run_study",
          "Nodes whose hosting >= 5 MW (green on the map), the best one recommended."),
        q("Which nodes can take the least solar, and why?", "Constraints", ["hosting_capacity"], "run_study",
          "Lowest-hosting nodes with the binding limit (voltage, loading, reverse flow)."),
        q("Maximum PV at the tail end before overvoltage?", "Hosting", ["hosting_capacity"], "run_study",
          "Hosting kW at the tail node.", options={"nodes": ["<tail node>"]}),
        q("Test hosting capacity on 40 nodes in 100 kW steps.", "Hosting", ["hosting_capacity"], "run_study",
          "Finer, wider sweep.", options={"max_nodes": 40, "step_kw": 100}),
        q("How much more solar can we connect if 1 MW is already added at Meadow View?", "Hosting after DER",
          ["hosting_capacity"], "what_if", "Hosting with the 1 MW PV in place.", edits=[PV1],
          notes="A scenario + hosting_capacity; asked through what_if with studies [hosting_capacity]."),
    ],
    "capacitor_placement": [
        q("Where are the best locations to install capacitor banks on this feeder, and how much will each improve "
          "voltage and reduce losses?", "Placement", ["capacitor_placement"], "run_study",
          "Banks (node, kvar, fixed/switched), losses before -> after, lowest voltage before -> after."),
        q("Where should capacitors go to reduce losses?", "Losses", ["capacitor_placement"], "run_study",
          "Losses-first objective.", options={"objective": "losses_then_voltage"}),
        q("Improve the tail-end voltage with capacitors.", "Voltage", ["capacitor_placement"], "run_study",
          "Voltage-first objective.", options={"objective": "voltage_then_losses"}),
        q("What is the optimal size of capacitor banks, max 3 banks?", "Sizing", ["capacitor_placement"],
          "run_study", "Up to 3 banks with sizes.", options={"max_banks": 3}),
        q("Suggest capacitor banks using only 300 and 600 kvar units.", "Sizing", ["capacitor_placement"],
          "run_study", "Placement restricted to those sizes.", options={"bank_sizes_kvar": [300, 600]}),
        q("Do we need switched or fixed capacitors?", "Type", ["capacitor_placement"], "run_study",
          "Banks that overcompensate at light load are proposed as switched (with on/off pu)."),
        q("Apply the capacitor recommendation to the network.", "Apply", ["capacitor_placement"],
          "apply_study_recommendation", "Approval card; after approval the bank is added (undoable) and a power "
          "flow re-runs.", notes="Say 'Apply recommendation 1 of study st_...' or press the card button."),
        q("How much does the 600 kvar bank at N47 improve power factor at the head?", "Power factor",
          ["powerflow"], "what_if", "Source kW/kvar before -> after (pf from them).",
          edits=[{"op": "add_capacitor", "at": {"node": "N47"}, "kvar": 600}]),
    ],
    "protection_adequacy": [
        q("Are our protective devices adequately rated for fault conditions, and are there any locations where a "
          "breaker could fail to safely clear a short circuit?", "Fault duty", ["protection_adequacy"], "run_study",
          "Devices failing duty (margin < 20 %), the worst one (CB-13664 10 %), max fault kA, ratings assumed."),
        q("What is the maximum fault current at the substation?", "Fault level", ["protection_adequacy"],
          "run_study", "3-phase fault at the head (26.3 kA); fault_current overlay."),
        q("Which fuses will not blow for a fault at the end of their zone?", "Reach", ["protection_adequacy"],
          "run_study", "STUDY-SC-002 devices: smallest zone fault vs pickup."),
        q("Are there sections that no protective device clears?", "Coverage", ["protection_adequacy"], "run_study",
          "STUDY-SC-003 sections."),
        q("Check fuse-breaker coordination.", "Coordination", ["protection_adequacy"], "run_study",
          "STUDY-SC-004 pairs (rating-based; no TCC curves in the data)."),
        q("What is the fault current at the tail end with 20 ohm fault resistance?", "Fault level",
          ["protection_adequacy"], "run_study", "Minimum fault currents per node.",
          options={"fault_resistance_ohm": [0, 20]}),
        q("If the source becomes stronger (500 MVA), are the breakers still OK?", "Source change",
          ["protection_adequacy"], "what_if", "Fault duty with the stronger source.",
          edits=[{"op": "set_source", "mva_sc3": 500}],
          notes="Scenario + protection: what_if with studies [protection_adequacy]."),
        q("Which breaker has the smallest margin?", "Fault duty", ["protection_adequacy"], "run_study",
          "Device table sorted worst first; fault_margin overlay."),
    ],
    "bess_siting": [
        q(f"Analyze the {PLACE} network to identify the optimal BESS locations and minimum number of containers, "
          "optimizing battery sizing and charging/discharging schedules to maximize peak-load reduction while "
          "satisfying power, energy and state-of-charge constraints.", "Siting + schedule", ["bess_siting"],
          "run_study", "Sites, containers, kW/kWh, discharge/charge hours, peak before -> after (-16.5 %), curve of "
          "reduction per container count."),
        q("Where should we put batteries to shave the peak by 15 %?", "Target", ["bess_siting"], "run_study",
          "Smallest container count meeting 15 %.", options={"target_peak_reduction_pct": 15}),
        q("How many 500 kW / 1 MWh containers do we need?", "Count", ["bess_siting"], "run_study",
          "Minimum count with diminishing returns shown."),
        q("Optimise BESS with 250 kW / 500 kWh containers, at most 4.", "Sizing", ["bess_siting"], "run_study",
          "Same with that container and limit.",
          options={"container": {"kw": 250, "kwh": 500}, "max_containers": 4}),
        q("What charge / discharge schedule should the battery follow?", "Schedule", ["bess_siting"], "run_study",
          "Hourly schedule and SoC (line chart)."),
        q("Does the battery schedule create any new violations?", "Check", ["bess_siting"], "run_study",
          "hours_with_new_violations from the 24 verification solves."),
        q("After 20 % load growth, where should batteries go?", "Growth + BESS", ["bess_siting"], "what_if",
          "BESS siting on the grown network.", edits=[LOAD20],
          notes="Scenario + BESS: what_if with studies [powerflow, bess_siting]."),
    ],
    "losses_energy": [
        q("How much energy is lost per day on this feeder?", "Energy", ["losses_energy"], "run_study",
          "kWh/day lost and %, annual estimate."),
        q("Where are the losses?", "Location", ["losses_energy"], "run_study",
          "Sections with most kWh/day (losses overlay, table)."),
        q("What are the annual technical losses in MWh?", "Energy", ["losses_energy"], "run_study",
          "annual_losses_mwh_estimate (daily x 365)."),
        q("At what hour are losses highest?", "Time", ["losses_energy"], "run_study",
          "Peak hour and peak losses; line chart over the day."),
        q("Calculate daily losses with our own load profile.", "Profile", ["losses_energy"], "run_study",
          "Uses the 24 values given.", options={"profile": "[24 hourly multipliers]"}),
        q("How much daily energy do we save by reconductoring HTC-2192?", "Saving", ["losses_energy"], "what_if",
          "Daily losses with the new conductor vs today.",
          edits=[{"op": "replace_conductor", "target": {"section": "HTC-2192"}, "equipment_id": "<library item>"}]),
    ],
    "contingency_n1": [
        q("If section HTC-2192 trips, how much load is lost?", "Outage", ["contingency_n1"], "run_study",
          "Lost kW, best tie, restored kW.", options={"elements": ["HTC-2192"]}),
        q("Run an N-1 contingency analysis.", "N-1", ["contingency_n1"], "run_study",
          "All isolatable outages with lost / restored / unserved kW."),
        q("Which outage leaves the most customers without supply?", "Worst case", ["contingency_n1"], "run_study",
          "Worst outage (BS-117143-1, 4,624 kW)."),
        q("Can any outage be restored through the tie switch?", "Restoration", ["contingency_n1"], "run_study",
          "Restorable count; backfeed overloads if any."),
        q("If S4 trips, can we backfeed from the tie at D88?", "Backfeed", ["powerflow"], "what_if",
          "Served load %, worst voltage on the backfed part, tie overload.",
          edits=[{"op": "disable_element", "section": "S4"}, {"op": "set_switch", "device": "switch:D88",
                                                                "state": "closed"}]),
        q("Does the backfeed overload anything when the tie closes?", "Backfeed", ["contingency_n1"], "run_study",
          "STUDY-PF-003 on the backfeed path per outage."),
    ],
    "voltage_regulation": [
        q("Can we use CVR to save energy?", "CVR", ["voltage_regulation"], "run_study",
          "Lowest safe set point (0.98 pu), kWh/day and % saved, peak kW saved."),
        q("How often do the regulators change taps?", "Regulators", ["voltage_regulation"], "run_study",
          "Tap operations per day (STUDY-REG-001 if > 30)."),
        q("Are the capacitors switching too often?", "Capacitors", ["voltage_regulation"], "run_study",
          "Switchings per day (STUDY-REG-002 if > 4)."),
        q("What if we lower the bus voltage to 0.98 pu?", "Set point", ["powerflow"], "what_if",
          "Voltage everywhere; tail-end low voltage check.", edits=[{"op": "set_source", "pu": 0.98}]),
        q("Set regulator REG-1 to 124 V with a 2 V band - what changes?", "Settings", ["voltage_regulation"],
          "what_if", "Taps and voltages over the day with the new setting.",
          edits=[{"op": "set_control", "device": "regulator:REG-1", "params": {"vreg": 124, "band": 2}}],
          notes="Scenario + regulation: what_if with studies [voltage_regulation]."),
        q("Apply the CVR recommendation.", "Apply", ["voltage_regulation"], "apply_study_recommendation",
          "Approval card; the source set point is changed after approval (undoable)."),
    ],
    "unbalance": [
        q("Is the feeder unbalanced?", "Check", ["unbalance"], "run_study",
          "Worst VUF, head phase currents and current unbalance %, load per phase."),
        q("Which laterals should move to balance the phases?", "Rebalance", ["unbalance"], "run_study",
          "Moves (lateral, kW, from -> to phase) verified by a solve; unbalance after."),
        q("What is the neutral current / current unbalance at the head?", "Head currents", ["unbalance"],
          "run_study", "Phase currents A/B/C and % unbalance."),
        q("Move lateral HTC-500 from phase A to phase C - what happens?", "What-if move", ["powerflow"], "what_if",
          "Network rewritten and solved: unbalance and losses after.",
          edits=[{"op": "set_phase", "section": "HTC-500", "phases": "C"}]),
        q("Apply the phase balancing recommendation.", "Apply", ["unbalance"], "apply_study_recommendation",
          "Approval card; lateral sections, devices and loads change phase after approval (undoable)."),
        q("Any node above the 2 % voltage unbalance limit?", "Limit", ["unbalance"], "run_study",
          "nodes_over_limit and STUDY-PF-006 findings."),
    ],
    "harmonics": [
        q("What is the THD on this feeder?", "Distortion", ["harmonics"], "run_study",
          "Highest THD % and node, nodes over IEEE 519 limits; thd overlay."),
        q("Is there harmonic resonance risk with the capacitor banks?", "Resonance", ["harmonics"], "run_study",
          "Resonance order of each bank, banks near 3/5/7/11/13 flagged."),
        q("Check power quality against IEEE 519.", "Compliance", ["harmonics"], "run_study",
          "THD and single-harmonic limits MV/LV."),
        q("Which nodes have the worst 5th harmonic?", "Distortion", ["harmonics"], "run_study",
          "Worst order per node in the table."),
        q("THD if commercial loads are 80 % non-linear?", "Sensitivity", ["harmonics"], "run_study",
          "Distortion with that share.", options={"nonlinear_share": {"commercial": 0.8}}),
        q("Use a measured spectrum: 5th 25 %, 7th 15 %.", "Spectrum", ["harmonics"], "run_study",
          "Distortion with that spectrum.", options={"spectrum": {"5": 25, "7": 15}}),
        q("If we switch off capacitor CAP-6, does the distortion drop?", "Mitigation", ["harmonics"], "what_if",
          "THD with the bank out of service vs today.",
          edits=[{"op": "disable_element", "device": "shunt_capacitor:CAP-6"}],
          notes="Scenario + harmonics: what_if with studies [harmonics]."),
    ],
    "reliability": [
        q("What are SAIFI and SAIDI on this feeder?", "Indices", ["reliability"], "run_study",
          "SAIFI /yr, SAIDI h/yr, CAIDI h, ENS kWh/yr, ASAI."),
        q("How many outages per year do customers see?", "Indices", ["reliability"], "run_study", "SAIFI."),
        q("Where should we add fuses to improve reliability?", "Protection placement", ["reliability"], "run_study",
          "Proposed fuses / reclosers and SAIDI before -> after."),
        q("Which sections cause the most customer-hours lost?", "Causes", ["reliability"], "run_study",
          "Section table with share of customer-hours."),
        q("Recommend reclosers only, at most 3.", "Protection placement", ["reliability"], "run_study",
          "Same with reclosers.", options={"protection_kind": "recloser", "max_devices": 3}),
        q("SAIDI with overhead line failure rate 0.2 per km per year?", "Sensitivity", ["reliability"], "run_study",
          "Indices with that rate.", options={"rates": {"overhead_line": {"per_km": 0.2, "repair_h": 4}}}),
        q("What if we add a recloser at the start of HTC-2192?", "What-if device", ["reliability"], "what_if",
          "SAIFI/SAIDI with the recloser vs today.",
          edits=[{"op": "add_protection", "section": "HTC-2192", "protection": "recloser"}],
          notes="Scenario + reliability: what_if with studies [reliability]."),
        q("Apply the fuse recommendation.", "Apply", ["reliability"], "apply_study_recommendation",
          "Approval card; new fuse devices at the start of the sections after approval (undoable)."),
        q("How much energy is not supplied per year?", "ENS", ["reliability"], "run_study", "ENS kWh/yr."),
    ],
}

# More phrasings and cases per study type (the same tools; listed so people see the range).
QUESTIONS["powerflow"] += [
    q("Give me the voltage profile of feeder RVSD-11KV-013272.", "Voltage", ["powerflow"], "run_study",
      "Voltage overlay along the feeder, lowest / highest node."),
    q("Are there any overvoltages at night when load is low?", "Load levels", ["powerflow"], "run_study",
      "Highest voltage at 10 % load (STUDY-PF-002).", options={"load_levels": [0.1]}),
    q("Which node has the lowest voltage?", "Voltage", ["powerflow"], "run_study",
      "min_voltage_node with its pu; a 'worst' marker on the map."),
    q("What is the peak load and source power factor of the feeder?", "Loading", ["powerflow"], "run_study",
      "load_kw / load_kvar and source kW / kvar (pf from them)."),
    q("Are any parts of the feeder dead (not energised)?", "Topology", ["powerflow"], "run_study",
      "dead_nodes and de-energised nodes behind open switches."),
    q("What if both transformers at the market are replaced with 630 kVA units?", "Uprating", ["powerflow"],
      "what_if", "Loading before -> after for both DTs.",
      edits=[{"op": "replace_transformer", "device": "transformer:DT-1234", "equipment_id": "<630 kVA item>"},
             {"op": "replace_transformer", "device": "transformer:DT-1235", "equipment_id": "<630 kVA item>"}]),
    q("What if we open breaker CB-13664?", "Switching", ["powerflow"], "what_if",
      "Everything downstream is lost: the answer lists the load and nodes de-energised.",
      edits=[{"op": "set_switch", "device": "breaker:CB-13664", "state": "open"}]),
    q("What if the 11 kV bus runs at 0.97 pu during the evening peak?", "Source", ["powerflow"], "what_if",
      "Tail-end voltage with a low bus; STUDY-PF-001 where it drops below 0.95.",
      edits=[{"op": "set_source", "pu": 0.97}]),
    q("If section HTC-2192 is reconductored and DT-1234 upgraded together, what is the combined effect?",
      "Combined change", ["powerflow"], "what_if", "Both edits in one scenario, compared with today.",
      edits=[{"op": "replace_conductor", "target": {"section": "HTC-2192"}, "equipment_id": "<library item>"},
             {"op": "replace_transformer", "device": "transformer:DT-1234", "equipment_id": "<400 kVA item>"}]),
    q("Compare two earlier studies st_a1 and st_b2.", "Compare", ["powerflow"], "compare_studies",
      "Compare card: figures as rows, studies as columns."),
]
QUESTIONS["load_growth"] += [
    q("What happens if load increases by 50 %?", "Growth", ["powerflow"], "what_if",
      "Today vs +50 %: violations by rule and where.",
      edits=[{"op": "scale_load", "target": {"feeder": True}, "factor": 1.5}]),
    q("How much headroom does this feeder have?", "Headroom", ["load_growth"], "run_study",
      "Growth factor where the first limit binds (= headroom %)."),
    q("What if commercial load grows 30 % after the new mall opens?", "Targeted growth", ["powerflow"], "what_if",
      "Growth only for commercial loads.",
      edits=[{"op": "scale_load", "target": {"consumer_class": "Commercial"}, "factor": 1.3}]),
    q("What if the load at node N47 triples?", "Targeted growth", ["powerflow"], "what_if",
      "Local overload / voltage drop around N47.",
      edits=[{"op": "scale_load", "target": {"node": "N47"}, "factor": 3.0}]),
    q("At what growth does the lowest voltage drop below 0.95 pu?", "Headroom", ["load_growth"], "run_study",
      "First factor for STUDY-PF-001 (bar chart crosses the limit line)."),
    q("Add a 1 MVA industrial load at the industrial area.", "New load", ["powerflow"], "what_if",
      "Voltage, loading and violations with the new load.",
      edits=[{"op": "add_load", "at": {"place": {"label": "the industrial area"}}, "kva": 1000, "pf": 0.85,
              "consumer_class": "industrial"}]),
    q("What if load grows 25 % in summer peak - is the trunk cable OK?", "Growth", ["powerflow"], "what_if",
      "Trunk loading at +25 %.", edits=[{"op": "scale_load", "target": {"feeder": True}, "factor": 1.25}]),
]
QUESTIONS["der_impact"] += [
    q(f"What if I install 500 kW solar on the school roof near {PLACE}?", "PV", ["der_impact"], "what_if",
      "Small PV: voltage rise and losses change, likely no violation.",
      edits=[{"op": "add_der", "kind": "pv", "kw": 500, "at": AT}]),
    q("Add a 2 MW PV plant at node N12 with volt-watt control.", "PV", ["der_impact"], "what_if",
      "PV curtails at high voltage; effect at light load.",
      edits=[{"op": "add_der", "kind": "pv", "kw": 2000, "at": {"node": "N12"}, "control": {"mode": "volt_watt"}}]),
    q("What if a 1 MW / 2 MWh battery follows this schedule: charge at night, discharge 18-22 h?", "Battery",
      ["der_impact"], "what_if", "Battery with a 24-value schedule (+ discharge, - charge).",
      edits=[{"op": "add_der", "kind": "bess", "kw": 1000, "kwh": 2000, "at": {"node": "N47"},
              "schedule": [-250] * 8 + [0] * 10 + [1000] * 4 + [0] * 2}]),
    q("Will 1 MW PV overload the transformer it connects to?", "Loading", ["der_impact"], "what_if",
      "Loading of elements near the connection at light load (export).", edits=[PV1]),
    q("What is the voltage rise at the PV connection point?", "Voltage", ["der_impact"], "what_if",
      "delta_voltage at the connection node (light load).", edits=[PV1]),
    q("Connect a 1.5 MW generator at the tail - does it fix the low voltage?", "Generator", ["der_impact"],
      "what_if", "Lowest voltage before -> after.",
      edits=[{"op": "add_der", "kind": "generator", "kw": 1500, "at": {"node": "<tail node>"}}]),
    q("Add 1 MW PV at Meadow View at 0.95 power factor.", "PV", ["der_impact"], "what_if",
      "PV absorbing reactive power to limit voltage rise.",
      edits=[{"op": "add_der", "kind": "pv", "kw": 1000, "pf": -0.95, "at": AT}],
      notes="Negative pf = absorbing vars."),
]
QUESTIONS["hosting_capacity"] += [
    q("Which part of the feeder is best for a large solar farm?", "Siting", ["hosting_capacity"], "run_study",
      "Highest-hosting nodes (green); recommendation 'Connect large PV at <node>'."),
    q("Is voltage or thermal limit the constraint for PV here?", "Constraints", ["hosting_capacity"], "run_study",
      "binding_limits count per limit."),
    q("What is the total PV the feeder can host?", "Hosting", ["hosting_capacity"], "run_study",
      "Per-node figures (the agent explains that they are not additive)."),
    q("Hosting capacity at nodes N12, N47 and N80.", "Hosting", ["hosting_capacity"], "run_study",
      "Three nodes only.", options={"nodes": ["N12", "N47", "N80"]}),
    q("If the trunk is reconductored, how much more PV can connect?", "Hosting after change",
      ["hosting_capacity"], "what_if", "Hosting with the new conductor.",
      edits=[{"op": "replace_conductor", "target": {"section": "HTC-2192"}, "equipment_id": "<library item>"}]),
]
QUESTIONS["capacitor_placement"] += [
    q("Recommend capacitors for this feeder.", "Placement", ["capacitor_placement"], "run_study",
      "Banks, kvar, effect on losses and voltage."),
    q("How much kvar compensation does the feeder need?", "Sizing", ["capacitor_placement"], "run_study",
      "total_kvar of the chosen banks."),
    q("Is there any benefit of a capacitor bank on this feeder at all?", "Justification", ["capacitor_placement"],
      "run_study", "Either banks with their gain or 'no bank qualifies' with the reason."),
    q("Will the proposed capacitor cause overvoltage at light load?", "Check", ["capacitor_placement"], "run_study",
      "max_voltage_light_before / after; switched bank proposed if needed."),
    q("Place one 450 kvar switched bank where it helps most.", "Sizing", ["capacitor_placement"], "run_study",
      "Best single location for that size.", options={"max_banks": 1, "bank_sizes_kvar": [450]}),
    q("What if we add two 300 kvar banks at N20 and N47?", "What-if banks", ["powerflow"], "what_if",
      "Your placement vs today (losses, voltage).",
      edits=[{"op": "add_capacitor", "at": {"node": "N20"}, "kvar": 300},
             {"op": "add_capacitor", "at": {"node": "N47"}, "kvar": 300}]),
]
QUESTIONS["protection_adequacy"] += [
    q("Can breaker CB-13664 interrupt the fault current at its location?", "Fault duty", ["protection_adequacy"],
      "run_study", "Max fault at CB-13664 vs its rating (margin 10 %)."),
    q("What is the minimum fault current at the end of the feeder?", "Fault level", ["protection_adequacy"],
      "run_study", "min_fault_a and where."),
    q("Which protective devices have assumed ratings?", "Data quality", ["protection_adequacy"], "run_study",
      "ratings_assumed / ratings_implausible with the device list."),
    q("Show the fault current map.", "Visualise", ["protection_adequacy"], "show_study_overlay",
      "fault_current overlay of the last protection study."),
    q("If we add a 1 MW generator, does the fault level exceed breaker ratings?", "DER fault contribution",
      ["protection_adequacy"], "what_if", "Fault duty with the generator's contribution.",
      edits=[{"op": "add_der", "kind": "generator", "kw": 1000, "at": {"node": "N47"}}]),
    q("Are the fuses on the laterals correctly sized for the fault level?", "Fault duty", ["protection_adequacy"],
      "run_study", "Fuse duty and reach rows of the device table."),
]
QUESTIONS["bess_siting"] += [
    q("What is the minimum number of BESS containers needed to cut the peak by 10 %?", "Count", ["bess_siting"],
      "run_study", "Smallest count reaching 10 %.", options={"target_peak_reduction_pct": 10}),
    q("Where is the best single site for a battery?", "Siting", ["bess_siting"], "run_study",
      "Top site and its schedule.", options={"max_containers": 2}),
    q("What is the state of charge of the battery over the day?", "Schedule", ["bess_siting"], "run_study",
      "SoC % line in the schedule chart."),
    q("How much do batteries reduce energy losses?", "Losses", ["bess_siting"], "run_study",
      "energy_losses_before / after kWh per day."),
    q("Battery sizing for peak shaving with a 1 MW / 2 MWh container.", "Sizing", ["bess_siting"], "run_study",
      "Siting with that container.", options={"container": {"kw": 1000, "kwh": 2000}}),
    q("Does the battery improve the minimum voltage?", "Voltage", ["bess_siting"], "run_study",
      "min_voltage_before / after."),
]
QUESTIONS["losses_energy"] += [
    q("What percentage of energy is lost as technical losses?", "Energy", ["losses_energy"], "run_study",
      "losses_pct_energy."),
    q("What is the load factor of the feeder?", "Load shape", ["losses_energy"], "run_study",
      "load_factor (average / peak)."),
    q("Which 10 sections should we reconductor first to cut losses?", "Prioritise", ["losses_energy"],
      "run_study", "Section table ranked by kWh/day lost."),
    q("Show me the losses map.", "Visualise", ["losses_energy"], "show_study_overlay",
      "losses overlay of the last losses study."),
    q("If load grows 20 %, how much do daily losses grow?", "Growth", ["losses_energy"], "what_if",
      "Daily kWh lost before -> after.", edits=[LOAD20]),
]
QUESTIONS["contingency_n1"] += [
    q("What if the trunk section BS-117143-1 fails?", "Outage", ["contingency_n1"], "run_study",
      "Lost kW (4,624), tie options.", options={"elements": ["BS-117143-1"]}),
    q("How many outages cannot be restored?", "N-1", ["contingency_n1"], "run_study",
      "with_unserved_load count."),
    q("Do we need a new tie switch? Where?", "Restoration", ["contingency_n1"], "run_study",
      "Outages with no restoration point to where a tie would help (the agent explains)."),
    q("Is this feeder N-1 secure?", "N-1", ["contingency_n1"], "run_study",
      "Secure only if every outage is restorable without overloads."),
    q("If section HTC-2192 trips during the peak, which customers are affected?", "Outage", ["contingency_n1"],
      "run_study", "Lost load and the de-energised area on the map.", options={"elements": ["HTC-2192"]}),
]
QUESTIONS["voltage_regulation"] += [
    q("Lower the voltage to save energy - how much can we save?", "CVR", ["voltage_regulation"], "run_study",
      "CVR saving kWh/day and %."),
    q("Are the regulator settings right?", "Regulators", ["voltage_regulation"], "run_study",
      "Taps, lowest voltage over the day, suggested settings."),
    q("What is the lowest voltage over the day with CVR?", "CVR", ["voltage_regulation"], "run_study",
      "cvr_lowest_voltage_pu; line chart today vs CVR."),
    q("Set capacitor CAP-6 to switch on below 0.97 pu and off above 1.03 pu.", "Settings",
      ["voltage_regulation"], "what_if", "Switchings per day with the new thresholds.",
      edits=[{"op": "set_control", "device": "shunt_capacitor:CAP-6", "params": {"on_pu": 0.97, "off_pu": 1.03}}]),
    q("How much peak demand reduction does CVR give?", "CVR", ["voltage_regulation"], "run_study",
      "cvr_peak_reduction_kw."),
]
QUESTIONS["unbalance"] += [
    q("What is the load on each phase?", "Phase loads", ["unbalance"], "run_study", "phase_kw bar chart."),
    q("How many single-phase laterals are there?", "Inventory", ["unbalance"], "run_study",
      "single_phase_laterals."),
    q("Balance the phases with at most 3 moves.", "Rebalance", ["unbalance"], "run_study",
      "Up to 3 moves.", options={"max_moves": 3}),
    q("Does rebalancing reduce losses?", "Losses", ["unbalance"], "run_study", "losses_kw before -> after."),
    q("Show me the unbalance map.", "Visualise", ["unbalance"], "show_study_overlay",
      "unbalance overlay of the last study."),
]
QUESTIONS["harmonics"] += [
    q("Is there a power quality problem on this feeder?", "Compliance", ["harmonics"], "run_study",
      "Distortion vs IEEE 519 (the agent also mentions unbalance if asked)."),
    q("What is the resonance frequency of the capacitor banks?", "Resonance", ["harmonics"], "run_study",
      "Resonance order h (x 50 Hz) per bank."),
    q("Which harmonic order dominates?", "Distortion", ["harmonics"], "run_study",
      "Worst order per node (usually 3rd on LV, 5th on MV)."),
    q("Check distortion only up to the 7th harmonic.", "Scope", ["harmonics"], "run_study",
      "Orders 3, 5, 7.", options={"harmonics": [3, 5, 7]}),
    q("Will a 600 kvar capacitor at N47 cause resonance?", "Resonance", ["harmonics"], "what_if",
      "Resonance order of the new bank.", edits=[{"op": "add_capacitor", "at": {"node": "N47"}, "kvar": 600}]),
    q("Show me the THD map.", "Visualise", ["harmonics"], "show_study_overlay", "thd overlay of the last study."),
]
QUESTIONS["reliability"] += [
    q("How reliable is this feeder?", "Indices", ["reliability"], "run_study", "SAIFI, SAIDI, CAIDI, ENS."),
    q("What is the average outage duration (CAIDI)?", "Indices", ["reliability"], "run_study", "CAIDI h."),
    q("Which areas have the longest interruptions?", "Location", ["reliability"], "run_study",
      "interruptions overlay (red = most h/yr)."),
    q("What if cable repairs take 12 hours instead of 8?", "Sensitivity", ["reliability"], "run_study",
      "Indices with the longer repair.", options={"rates": {"cable": {"per_km": 0.05, "repair_h": 12}}}),
    q("If we close tie SW-7, does SAIDI change?", "Topology", ["reliability"], "what_if",
      "Indices with the new topology (radial model, no backfeed).",
      edits=[{"op": "set_switch", "device": "switch:SW-7", "state": "closed"}]),
    q("Show me the interruptions map.", "Visualise", ["reliability"], "show_study_overlay",
      "interruptions overlay of the last study."),
]


# Phase 6 questions on existing study types
EV = {"op": "add_load", "at": AT, "kva": 368, "pf": 0.95, "consumer_class": "EV", "profile": "ev_home"}
QUESTIONS["load_growth"] += [
    q(f"Add 50 EV chargers of 7 kW at {PLACE}.", "EV", ["powerflow", "losses_energy"], "what_if",
      "Peak and daily effect: the evening EV peak (ev_home shape), daily energy and losses.", edits=[EV]),
    q(f"What if 500 kW of EV fast charging is installed at the mall in {PLACE}?", "EV",
      ["powerflow", "losses_energy"], "what_if", "Public-charging shape (peaks in the evening).",
      edits=[{"op": "add_load", "at": AT, "kva": 526, "pf": 0.95, "consumer_class": "EV", "profile": "ev_public"}]),
    q("A bus depot will charge 2 MW at night - does the feeder cope?", "EV", ["powerflow", "losses_energy"],
      "what_if", "Night-time depot shape; the feeder peak may not move.",
      edits=[{"op": "add_load", "at": {"place": {"label": "the bus depot"}}, "kva": 2105, "pf": 0.95,
              "consumer_class": "EV", "profile": "ev_depot"}]),
    q("What if all commercial loads follow a daytime shop profile?", "Profiles", ["losses_energy"], "what_if",
      "Daily energy and losses with that shape.",
      edits=[{"op": "set_profile", "target": {"consumer_class": "Commercial"}, "profile": "commercial"}]),
    q("Farm pumps run only at night - what are the daily losses?", "Profiles", ["losses_energy"], "what_if",
      "Agricultural pump shape (night).",
      edits=[{"op": "set_profile", "target": {"consumer_class": "Agricultural"}, "profile": "agricultural_pump"}]),
]
QUESTIONS["reliability"] += [
    q("What is MAIFI with fuse saving off?", "Momentary", ["reliability"], "run_study",
      "Momentary vs sustained interruptions with the fuse-blowing scheme.", options={"fuse_saving": False}),
    q("How many momentary interruptions do customers see a year?", "Momentary", ["reliability"], "run_study",
      "MAIFI (needs a reclosing device upstream)."),
    q("SAIDI per customer using our customer counts.", "Customers", ["reliability"], "run_study",
      "Indices weighted by the given counts.", options={"customers": {"<load device id>": 120}}),
    q("Reliability per supply point rather than per customer.", "Customers", ["reliability"], "run_study",
      "Each load counted once.", options={"basis": "supply_points"}),
    q("Does the battery behind fuse F3 improve SAIDI if it can island?", "Islanding", ["reliability"], "what_if",
      "Indices with DER islands credited during upstream repairs.",
      edits=[{"op": "add_der", "kind": "bess", "kw": 200, "kwh": 2000, "at": {"node": "N2L"}}],
      options={"islanding": True}),
    q("What is the payback of the fuses you recommend?", "Economics", ["reliability"], "run_study",
      "economics: yearly benefit from avoided energy not supplied, cost, payback, NPV."),
]
QUESTIONS["capacitor_placement"] += [
    q("Is the capacitor bank worth it? What is the payback?", "Economics", ["capacitor_placement"], "run_study",
      "Yearly loss saving x energy price vs installed cost (600 kvar: about 47 years)."),
    q("Payback with energy at INR 9 per kWh and capacitors at INR 900 per kvar?", "Economics",
      ["capacitor_placement"], "run_study", "Same with your prices.",
      options={"economics": {"energy_price_per_kwh": 9, "costs": {"capacitor_per_kvar": 900}}}),
]
QUESTIONS["voltage_regulation"] += [
    q("How much money does CVR save a year?", "Economics", ["voltage_regulation"], "run_study",
      "Energy and demand saved x tariffs (no investment)."),
]
QUESTIONS["bess_siting"] += [
    q("What is the payback of the batteries?", "Economics", ["bess_siting"], "run_study",
      "Demand charge saved + losses saved vs battery cost (3 containers: about 24 years)."),
    q("Apply the battery recommendation to the network.", "Apply", ["bess_siting"], "apply_study_recommendation",
      "Approval card; the battery sites become bess devices (phase 9)."),
]
QUESTIONS["der_impact"] += [
    q("Add the 1 MW PV to the network permanently.", "Apply", ["der_impact"], "apply_study_recommendation",
      "A PV device at the node after approval; the export then gives the same result as the what-if."),
]
QUESTIONS["harmonics"] += [
    q("THD with six-pulse drives at the industrial loads.", "Spectra", ["harmonics"], "run_study",
      "Class spectrum for industrial loads.", options={"spectrum_by_class": {"industrial": {"5": 25, "7": 12}}}),
    q("Load LD-17 has a measured spectrum 5th 30 %, 7th 18 % - recheck THD.", "Spectra", ["harmonics"], "run_study",
      "That load's own spectrum, the rest by class.", options={"spectrum_by_load": {"LD-17": {"5": 30, "7": 18}}}),
    q("Will 500 kW of EV chargers raise the THD?", "EV", ["harmonics"], "what_if", "EV-charger class spectrum.",
      edits=[{"op": "add_load", "at": AT, "kva": 526, "pf": 0.95, "consumer_class": "EV"}]),
]

QUESTIONS["protection_coordination"] = [
    q("Are the fuses coordinated?", "Coordination", ["protection_coordination"], "run_study",
      "Pairs checked, miscoordinated pairs with margins, worst pair."),
    q("Check relay grading and time dial settings.", "Grading", ["protection_coordination"], "run_study",
      "Suggested time dials so every relay pair has 0.3 s."),
    q("Does the breaker trip before the lateral fuse for a fault on the lateral?", "Selectivity",
      ["protection_coordination"], "run_study", "Times of the fuse and the breaker at that fault."),
    q("Show me the TCC curves of the worst pairs.", "Curves", ["protection_coordination"], "run_study",
      "Curve points in the result (chart data)."),
    q("Coordination with CB-13664 on IEC very inverse, TMS 0.3, pickup 400 A.", "Settings",
      ["protection_coordination"], "run_study", "Your settings instead of the assumed ones.",
      options={"settings": {"CB-13664": {"curve": "iec_vi", "tms": 0.3, "pickup_a": 400}}}),
    q("Which devices take more than 2 s to clear the smallest fault?", "Slow clearing",
      ["protection_coordination"], "run_study", "STUDY-TCC-002 devices."),
    q("If I add a recloser at HTC-2192, is it coordinated with the fuses below?", "What-if device",
      ["protection_coordination"], "what_if",
      "Note: devices added by a scenario are not yet in the coordination model.",
      edits=[{"op": "add_protection", "section": "HTC-2192", "protection": "recloser"}],
      notes="Limit: the study reads devices from the stored network."),
    q("What is the CTI between the head breaker and the next relay?", "Margins", ["protection_coordination"],
      "run_study", "Margin of that pair."),
]
QUESTIONS["arc_flash"] = [
    q("What is the arc flash energy at the breaker?", "Incident energy", ["arc_flash"], "run_study",
      "cal/cm² at the breaker location and its clearing device / time."),
    q("Which PPE category do linemen need on this feeder?", "PPE", ["arc_flash"], "run_study",
      "Locations per PPE category (bar chart)."),
    q("Where is the arc flash hazard above 40 cal/cm²?", "Danger", ["arc_flash"], "run_study",
      "STUDY-AF-001 locations."),
    q("Arc flash boundary at the 415 V boards?", "Boundary", ["arc_flash"], "run_study",
      "Boundary in mm per LV location."),
    q("Does a faster breaker setting reduce the arc flash energy?", "Mitigation",
      ["protection_coordination", "arc_flash"], "run_study x2",
      "Run with your settings: arc_flash uses the coordination curves.",
      options={"settings": {"CB-13664": {"curve": "iec_vi", "tms": 0.05}}}),
    q("If the source fault level rises to 500 MVA, how does the arc flash energy change?", "Source",
      ["arc_flash"], "what_if", "Higher fault current, faster or slower clearing.",
      edits=[{"op": "set_source", "mva_sc3": 500}]),
]
QUESTIONS["motor_starting"] = [
    q("Can we start a 200 kW motor at the pump house?", "Start", ["motor_starting"], "run_study",
      "Dip at the motor and customers, can it start, starter needed, time to speed.",
      options={"kw": 200, "place": {"label": "pump house"}}),
    q("Voltage dip when a 1 MW compressor starts on node N4.", "Dip", ["motor_starting"], "run_study",
      "Constant-torque load; dip and acceleration.", options={"kw": 1000, "node": "N4", "load_type": "constant"}),
    q("Start a 75 kW pump at the water works with a star-delta starter.", "Starter", ["motor_starting"],
      "run_study", "That starter assessed, the smallest one recommended.",
      options={"kw": 75, "place": {"label": "water works"}, "starter": "star_delta"}),
    q("Which starter does a 300 kW motor at N12 need?", "Starter", ["motor_starting"], "run_study",
      "DOL -> star-delta -> autotransformer -> soft -> VFD, first one inside the limits.",
      options={"kw": 300, "node": "N12"}),
    q("The crusher starts 6 times an hour - is the flicker OK?", "Flicker", ["motor_starting"], "run_study",
      "Customer limit 3 % for frequent starts.", options={"kw": 250, "node": "N12", "starts_per_hour": 6,
                                                          "load_type": "constant"}),
    q("Would a capacitor at the motor bus help the start?", "Mitigation", ["motor_starting"], "run_study",
      "Starting-capacitor option (verified) when DOL fails.", options={"kw": 200, "node": "N2L"}),
]
QUESTIONS["yearly_energy"] = [
    q("What are the annual energy losses?", "Energy", ["yearly_energy"], "run_study",
      "MWh delivered and lost over a year, by month."),
    q("Run an 8760 yearly simulation.", "8760", ["yearly_energy"], "run_study", "Representative days unless 8760 "
      "values are given (then hour by hour).", options={"method": "hourly"}),
    q("How many hours a year is the voltage below the limit?", "Limits", ["yearly_energy"], "run_study",
      "hours_undervoltage, and per node."),
    q("How much does transformer DT-1234 age in a year?", "Ageing", ["yearly_energy"], "run_study",
      "Ageing factor per DT (IEEE C57.91 proxy)."),
    q("Annual energy with a temperate climate profile.", "Profile", ["yearly_energy"], "run_study",
      "Winter-peaking monthly factors.", options={"climate": "temperate"}),
    q(f"How much energy would 1 MW PV at {PLACE} produce in a year, and the losses then?", "DER",
      ["yearly_energy"], "what_if", "PV MWh, losses with PV, peak.", edits=[PV1]),
    q("With 20 % load growth, how many hours a year are transformers overloaded?", "Growth", ["yearly_energy"],
      "what_if", "hours_overload after growth.", edits=[LOAD20]),
]
QUESTIONS["microgrid_island"] = [
    q("Can the area below SW-12 run as a microgrid for 4 hours?", "Island", ["microgrid_island"], "run_study",
      "Holds or not, battery needed, unserved energy.", options={"boundary": "SW-12", "duration_h": 4}),
    q("Can the battery keep the colony behind switch SW-9 running overnight during an outage?", "Night",
      ["microgrid_island"], "run_study", "Outage from 18:00 for 14 h.",
      options={"boundary": "SW-9", "start_hour": 18, "duration_h": 14}),
    q("Add a 500 kW / 2 MWh battery and 1 MW PV below SW-12 - can it island for a day?", "Island with new DER",
      ["microgrid_island"], "what_if", "Island check with the new DER.",
      edits=[{"op": "add_der", "kind": "bess", "kw": 500, "kwh": 2000, "at": {"node": "N47"}},
             {"op": "add_der", "kind": "pv", "kw": 1000, "at": {"node": "N47"}}],
      options={"boundary": "SW-12", "duration_h": 24}),
    q("How big a battery do we need to keep the hospital feeder section alive for 6 hours?", "Sizing",
      ["microgrid_island"], "run_study", "battery_kwh_needed / battery_kw_needed; recommendation to apply.",
      options={"boundary": "<section id>", "duration_h": 6}),
    q("Will the island voltage be OK with the battery as the grid-forming source?", "Island flow",
      ["microgrid_island"], "run_study", "Island power flow at the worst hour (min voltage, loading).",
      options={"boundary": "SW-12"}),
]
SUBSTATION: list[dict[str, Any]] = [
    q("Run a load flow on both feeders of Ashbourne.", "Substation", ["powerflow"], "run_study (substation)",
      "One result for both feeders joined at the substation bus; a per-feeder table."),
    q("Check N-1 contingency for all feeders of Ashbourne substation.", "Substation N-1", ["contingency_n1"],
      "run_study (substation)", "Outages can be backfed from the other feeder through ties (backfed_by)."),
    q("Can feeder CIM9004 backfeed CIM9083 if its head breaker trips?", "Backfeed", ["contingency_n1"],
      "run_study (substation)", "Restored kW through the tie 5436424:GS5788-4 (13 outages restored in the data)."),
    q("Which feeder of the substation has the most losses?", "Ranking", ["losses_energy"], "run_study (substation)",
      "Per-feeder losses ranked."),
    q("Add 1 MW PV at Meadow View and study the whole substation.", "Substation what-if", ["der_impact"],
      "what_if (substation)", "Scenario on the joined feeders; per-feeder effect.", edits=[PV1]),
    q("What is the fault level at the substation bus with all feeders?", "Substation protection",
      ["protection_adequacy"], "run_study (substation)", "Fault duty on the joined network."),
]

# Questions that run more than one study type: one what_if with several studies, or two steps.
MIXED: list[dict[str, Any]] = [
    q(f"Add 1 MW PV at {PLACE} - are the breakers still adequate?", "DER + protection",
      ["der_impact", "protection_adequacy"], "what_if", "Voltage/flow change AND fault duty with the PV's fault "
      "contribution; one card per study.", edits=[PV1]),
    q(f"Add 1 MW PV at {PLACE} - what is the THD?", "DER + harmonics", ["der_impact", "harmonics"], "what_if",
      "Scenario comparison and distortion with the inverter spectrum.", edits=[PV1]),
    q(f"Add 2 MW solar at {PLACE}, check protection and harmonics.", "DER + protection + harmonics",
      ["der_impact", "protection_adequacy", "harmonics"], "what_if", "Three cards: what-if, protection, harmonics.",
      edits=[{"op": "add_der", "kind": "pv", "kw": 2000, "at": AT}]),
    q(f"After adding 1 MW PV at {PLACE}, how much more solar can the feeder host?", "DER + hosting",
      ["der_impact", "hosting_capacity"], "what_if", "Hosting per node with the first plant in place.", edits=[PV1]),
    q(f"With 1 MW PV at {PLACE}, what happens to energy losses per day?", "DER + energy",
      ["der_impact", "losses_energy"], "what_if", "Daily kWh lost with PV vs today.", edits=[PV1],
      notes="losses_energy uses the PV irradiance curve over the day."),
    q(f"With 1 MW PV at {PLACE}, can we use CVR?", "DER + CVR", ["der_impact", "voltage_regulation"], "what_if",
      "CVR set point and savings with the PV.", edits=[PV1]),
    q(f"With 1 MW PV at {PLACE}, is the reliability of the area better?", "DER + reliability",
      ["der_impact", "reliability"], "what_if", "Indices (unchanged: the radial model does not count islanding) - "
      "the answer says so.", edits=[PV1], notes="DER does not change the analytic reliability model."),
    q("If load increases by 20 %, where should capacitors go?", "Growth + capacitors",
      ["powerflow", "capacitor_placement"], "what_if", "Grown network compared with today, then banks for it "
      "(600 kvar, losses 90.0 -> 88.9 kW).", edits=[LOAD20]),
    q("If load increases by 20 %, what happens to energy losses per day?", "Growth + energy",
      ["powerflow", "losses_energy"], "what_if", "Daily kWh lost after growth.", edits=[LOAD20]),
    q("If load increases by 20 %, where should batteries go to keep the peak below today's?", "Growth + BESS",
      ["powerflow", "bess_siting"], "what_if", "BESS sizing for the grown peak.", edits=[LOAD20]),
    q("If load increases by 20 %, are any N-1 outages now unrestorable?", "Growth + N-1",
      ["powerflow", "contingency_n1"], "what_if", "Contingencies on the grown network.", edits=[LOAD20]),
    q("If load increases by 20 %, how unbalanced will the phases be?", "Growth + unbalance",
      ["powerflow", "unbalance"], "what_if", "VUF and head currents after growth; lateral moves.", edits=[LOAD20]),
    q("If load increases by 20 %, what is the THD?", "Growth + harmonics", ["powerflow", "harmonics"], "what_if",
      "Distortion with more non-linear load.", edits=[LOAD20]),
    q("If load increases by 20 %, do the regulators tap too often?", "Growth + regulation",
      ["powerflow", "voltage_regulation"], "what_if", "Tap operations per day after growth.", edits=[LOAD20]),
    q("If load increases by 20 %, how much PV can still connect?", "Growth + hosting",
      ["powerflow", "hosting_capacity"], "what_if", "Hosting after growth.", edits=[LOAD20]),
    q("If load increases by 20 %, what is the fault duty of the breakers?", "Growth + protection",
      ["powerflow", "protection_adequacy"], "what_if", "Pickups follow the higher load; reach may shrink.",
      edits=[LOAD20]),
    q("Increase load by 20 % - energy losses per day and harmonics?", "Growth + 2 studies",
      ["powerflow", "harmonics", "losses_energy"], "what_if", "Three cards.", edits=[LOAD20]),
    q("With the tie switch SW-7 closed, run N-1 again.", "Switching + N-1", ["powerflow", "contingency_n1"],
      "what_if", "Restoration options with the new topology.",
      edits=[{"op": "set_switch", "device": "switch:SW-7", "state": "closed"}],
      notes="No percentage or DER in the question: the AI agent builds this one."),
    q("If the source fault level rises to 500 MVA, check protection and harmonics.", "Source + 2 studies",
      ["powerflow", "protection_adequacy", "harmonics"], "what_if", "Fault duty and resonance orders shift with "
      "the source.", edits=[{"op": "set_source", "mva_sc3": 500}]),
    q("If capacitor CAP-6 is taken out, what are the losses and the THD?", "Capacitor out + 2 studies",
      ["powerflow", "losses_energy", "harmonics"], "what_if", "Daily losses and distortion without the bank.",
      edits=[{"op": "disable_element", "device": "shunt_capacitor:CAP-6"}]),
    q("Add a recloser at the start of HTC-2192 and check the protection margins.", "Protection + reliability",
      ["reliability", "protection_adequacy"], "what_if", "SAIDI with the recloser; fault duty of the network "
      "(the added device is not in the fault-duty check: it is a reliability edit).",
      edits=[{"op": "add_protection", "section": "HTC-2192", "protection": "recloser"}]),
    q("Move lateral HTC-500 to phase C and check unbalance and losses.", "Phase move + 2 studies",
      ["unbalance", "losses_energy"], "what_if", "Network rewritten; VUF and daily losses after.",
      edits=[{"op": "set_phase", "section": "HTC-500", "phases": "C"}]),
    q("Reconductor HTC-2192 - how do losses, voltage and hosting change?", "Reconductor + 3 studies",
      ["powerflow", "losses_energy", "hosting_capacity"], "what_if", "Daily kWh saved and hosting gain.",
      edits=[{"op": "replace_conductor", "target": {"section": "HTC-2192"}, "equipment_id": "<library item>"}]),
    q("Lower the source to 0.98 pu: CVR saving and any harmonics issue?", "Set point + 2 studies",
      ["voltage_regulation", "harmonics"], "what_if", "CVR figures and THD at the lower voltage.",
      edits=[{"op": "set_source", "pu": 0.98}]),
    q("Compare: today, +20 % load, and +20 % load with 1 MW PV.", "Compare scenarios",
      ["powerflow", "der_impact"], "compare_studies", "Run the two what-ifs, then compare_studies: one table with "
      "figures as rows and studies as columns.",
      notes="Two or three studies, then 'compare st_a and st_b'."),
    q("Run capacitor placement, then apply it, then show the new voltage profile.", "Study -> apply -> check",
      ["capacitor_placement", "powerflow"], "run_study -> apply_study_recommendation", "Placement card, approval, "
      "then the power flow after the edit is shown on the map.", notes="Three turns; the apply re-runs powerflow."),
    q("Find the best battery sites, then check the fault levels with those batteries.", "BESS -> protection",
      ["bess_siting", "protection_adequacy"], "run_study -> what_if", "Second step uses the recommendation's "
      "add_der edits with studies [protection_adequacy] ('Try' button + ask).",
      notes="The battery recommendation is a scenario, so it can be fed into a second study."),
    q("Which is better for the tail-end voltage: a 600 kvar bank or a 500 kW battery?", "Alternatives",
      ["powerflow", "der_impact"], "what_if x2 -> compare_studies", "Two what-ifs, then a compare card.",
      notes="The AI agent runs both and compares."),
    q("Is this feeder healthy overall? Check limits, protection, losses, unbalance and reliability.",
      "Full health check", ["powerflow", "protection_adequacy", "losses_energy", "unbalance", "reliability"],
      "run_study x5", "Five study cards; the agent summarises the worst items.",
      notes="Without a scenario each study is its own run_study call (the AI agent chains them)."),
    q(f"Add 1 MW PV at {PLACE} and 20 % load growth - check protection.", "DER + growth + protection",
      ["der_impact", "protection_adequacy"], "what_if", "Both edits; fault duty on the changed network.",
      edits=[PV1, LOAD20]),
    q(f"Install 500 kW battery at {PLACE} - are the breakers still adequate?", "Battery + protection",
      ["der_impact", "protection_adequacy"], "what_if", "Fault duty with the battery.",
      edits=[{"op": "add_der", "kind": "bess", "kw": 500, "kwh": 1000, "at": AT}]),
    q(f"Connect 2 MW solar at {PLACE}, what happens to reliability?", "DER + reliability",
      ["der_impact", "reliability"], "what_if", "Indices (unchanged by DER in the radial model, said in the answer).",
      edits=[{"op": "add_der", "kind": "pv", "kw": 2000, "at": AT}]),
    q(f"Add 1 MW PV at {PLACE} - does it worsen the phase unbalance?", "DER + unbalance",
      ["der_impact", "unbalance"], "what_if", "VUF with the PV.", edits=[PV1]),
    q(f"Add 1 MW PV at {PLACE} - where should capacitors go now?", "DER + capacitors",
      ["der_impact", "capacitor_placement"], "what_if", "Banks for the network with PV.", edits=[PV1]),
    q(f"Add 1 MW PV at {PLACE} - run N-1 contingency.", "DER + N-1", ["der_impact", "contingency_n1"], "what_if",
      "Outages with the PV connected.", edits=[PV1]),
    q("If load increases by 30 %, check reliability and N-1.", "Growth + 2 studies",
      ["powerflow", "reliability", "contingency_n1"], "what_if", "ENS grows with load; outages on the grown network.",
      edits=[{"op": "scale_load", "target": {"feeder": True}, "factor": 1.3}]),
    q("If load increases by 20 %, do we still pass IEEE 519 and where should capacitors go?", "Growth + 2 studies",
      ["powerflow", "harmonics", "capacitor_placement"], "what_if", "THD and banks for the grown network.",
      edits=[LOAD20]),
    q("Upgrade DT-1234 to 400 kVA - losses per day and reliability?", "Uprating + 2 studies",
      ["powerflow", "losses_energy", "reliability"], "what_if", "Daily kWh and indices after the change.",
      edits=[{"op": "replace_transformer", "device": "transformer:DT-1234", "equipment_id": "<400 kVA item>"}]),
    q("Balance the phases, then apply it, then check THD.", "Study -> apply -> study",
      ["unbalance", "harmonics"], "run_study -> apply_study_recommendation -> run_study",
      "Unbalance card, approval, then harmonics on the changed network.", notes="Three turns."),
    q("Find where fuses help reliability, apply them, then check protection.", "Study -> apply -> study",
      ["reliability", "protection_adequacy"], "run_study -> apply_study_recommendation -> run_study",
      "New fuses are added after approval; the protection study then checks them (with assumed ratings).",
      notes="Three turns."),
    q("Run CVR, apply the set point, and show the daily losses afterwards.", "Study -> apply -> study",
      ["voltage_regulation", "losses_energy"], "run_study -> apply_study_recommendation -> run_study",
      "Set point applied after approval; losses_energy on the changed network."),
    q("Compare capacitor placement before and after 20 % growth.", "Compare",
      ["capacitor_placement", "powerflow"], "run_study + what_if -> compare_studies",
      "Two placement results side by side (banks, kvar, losses)."),
]

# Questions outside the service's scope today, so people know what not to expect.
NOT_SUPPORTED: list[tuple[str, str, str]] = [
    ("Transient (rotor-angle) stability of generators", "Dynamics",
     "OpenDSS has no proper exciter/governor models; motor starting is covered. A second engine (e.g. ANDES) would "
     "be needed."),
    ("Ground-fault, directional or distance relay coordination", "Protection",
     "Coordination covers phase overcurrent elements only."),
    ("Real relay settings and fuse curves from the field", "Protection",
     "tcc_setting is 0/DEFAULT in the data; give options.settings or fill the device attributes."),
    ("Arc flash for open-air equipment and with motor / DER contribution", "Safety",
     "Only the VCB electrode configuration; no motor or DER contribution."),
    ("Island frequency response, island-mode protection and black start", "DER",
     "microgrid_island is a steady-state energy and power-flow check."),
    ("Multi-feeder overlays on the map for every feeder at once", "Multi-feeder",
     "Results are split per feeder; the map shows one feeder at a time."),
    ("Apply a recommendation from a several-feeder study", "Apply",
     "Run the study on the feeder to change, then apply it there."),
    ("Measured harmonic spectra of every customer", "Harmonics",
     "Class spectra are typical; per-load spectra only when given."),
    ("Real customer counts per transformer", "Reliability",
     "Estimated from kVA unless options.customers or a device attribute gives them."),
    ("Exact tariffs, subsidies and financing of a recommendation", "Economics",
     "Screening figures from default prices; give options.economics for your own."),
]

OPS: list[tuple[str, str, str, str, str]] = [
    ("scale_load", "target, factor", "Load x factor (feeder, zone downstream_of, node, consumer_class)",
     "No (planning assumption)", "\"increase load by 20 %\", \"domestic load +15 %\""),
    ("add_load", "at, kva, pf?, phases?, consumer_class?, profile?", "New load at a node or place; with profile it "
     "follows that daily shape (EV)", "No (needs a supply point drawn)", "\"50 EV chargers of 7 kW at the market\""),
    ("add_der", "kind pv|bess|generator, at, kw, kwh?, control?, schedule?", "PVSystem / battery / generator",
     "Yes (phase 9: pv / bess / generator device at the node)", "\"1 MW PV at Meadow View\""),
    ("add_capacitor", "at, kvar, switched?", "New capacitor (and CapControl when switched)",
     "Yes (new section + shunt capacitor)", "\"300 kvar at N47\""),
    ("set_switch", "device, state", "Open or close a switching device", "Yes (device state)",
     "\"close tie SW-7\""),
    ("disable_element", "section | device", "Outage (series elements opened; capacitor disabled)",
     "No (study condition)", "\"if HTC-2192 trips\", \"switch off CAP-6\""),
    ("replace_conductor", "target {section}, equipment_id", "New line code", "Yes (equipment change)",
     "\"reconductor HTC-2192\""),
    ("replace_transformer", "device, equipment_id", "New kVA / impedance", "Yes (equipment change)",
     "\"upgrade DT-1234 to 400 kVA\""),
    ("set_source", "pu?, mva_sc3?, mva_sc1?, r1?, x1?", "Source set point or strength",
     "Yes (set point / impedance)", "\"bus at 0.98 pu\", \"fault level 500 MVA\""),
    ("set_control", "device, params", "Regulator vreg/band, capacitor on/off thresholds or state",
     "Yes (device attributes)", "\"set REG-1 to 124 V\""),
    ("set_phase", "section, phases", "Move a single-phase lateral to another phase (network rewritten)",
     "Yes (sections, devices, loads)", "\"move HTC-500 to phase C\""),
    ("add_protection", "section, protection fuse|recloser|breaker|sectionalizer",
     "Protective device at the start of a section (reliability zones)", "Yes (new device)",
     "\"add a recloser at HTC-2192\""),
    ("set_profile", "target, profile (name or 24 values)", "Loads follow a daily shape in daily studies (EV, "
     "commercial, pumps, ...)", "No (study input)", "\"commercial loads follow a shop profile\""),
]

VIS_ROWS: list[tuple[str, str, str, str, str, str]] = [
    ("voltage", "Voltage", "pu", "diverging", "0.9 red, 0.95 orange, 1.0 grey, 1.05 blue, 1.1 dark blue",
     "powerflow, every what-if, most studies"),
    ("loading", "Loading", "%", "sequential", "0 green, 50, 80 amber, 100 red, 120 dark red",
     "powerflow, every what-if, most studies"),
    ("delta_voltage", "Voltage change", "pu", "diverging", "-0.05 red ... 0 ... +0.05 blue",
     "what-if, load_growth, capacitor, BESS, CVR"),
    ("delta_loading", "Loading change", "% points", "diverging", "-30 green ... 0 ... +30 red",
     "what-if, load_growth, capacitor, BESS"),
    ("hosting_kw", "PV hosting capacity", "kW", "sequential", "0 red, 500, 1000, 2000, 5000 green",
     "hosting_capacity"),
    ("placements", "Proposed banks / batteries", "kvar or containers", "markers", "150-600 kvar",
     "capacitor_placement, bess_siting"),
    ("fault_margin", "Protection margin", "%", "diverging", "-100 red, 0, 20 amber, 50, 200 green",
     "protection_adequacy"),
    ("fault_current", "Fault current", "kA", "sequential", "0, 2, 5, 10, 20", "protection_adequacy"),
    ("losses", "Energy losses", "kWh/day", "sequential", "0, 5, 20, 50, 150", "losses_energy"),
    ("n1_unserved", "Unserved if it trips", "kW", "sequential", "0 green, 50, 250, 1000, 3000 dark red",
     "contingency_n1"),
    ("unbalance", "Voltage unbalance", "% (V2/V1)", "sequential", "0, 0.5, 1, 2 (limit), 3", "unbalance"),
    ("thd", "Voltage distortion (THD)", "%", "sequential", "0, 1.5, 3, 5 (MV limit), 8 (LV limit)", "harmonics"),
    ("interruptions", "Expected interruption time", "h/yr", "sequential", "0 green, 1, 3, 6, 12 red",
     "reliability"),
]

VIS_ROWS += [
    ("coordination", "Coordination margin", "s", "diverging", "-0.5 red, 0, +0.2 light green, +0.5 green",
     "protection_coordination"),
    ("arc_flash", "Arc-flash incident energy", "cal/cm²", "sequential", "0, 1.2, 4, 8, 25, 40 dark red", "arc_flash"),
    ("voltage_dip", "Voltage dip during the start", "%", "sequential", "0, 1, 3, 6, 15 red", "motor_starting"),
    ("yearly_losses", "Energy losses per year", "MWh/yr", "sequential", "0, 2, 7, 20, 50", "yearly_energy"),
    ("island", "Island voltage", "pu", "diverging", "grey outside; 0.9 red, 1.0 green, 1.1 red", "microgrid_island"),
]

UI_ROWS: list[tuple[str, str]] = [
    ("Map overlay", "The feeder's nodes, sections and devices are coloured by the overlay value (colour scale in the "
     "legend). Source gridplan-study; layers gridplan-study-sections, -points, -markers, -labels."),
    ("Legend (top left)", "Title, unit, colour stops, overlay chips (switch overlay), load-level chips (1.0 / 0.1), "
     "and the study's result table; clicking a row flies to and outlines the element."),
    ("Markers", "worst (worst point), connection (where a DER connects), placement (proposed bank / battery / move "
     "/ fuse), failing_device (protection or resonance problem), violation_new (new violation of a what-if). Labels "
     "show from zoom 16 when there are many."),
    ("Chat card", "Metrics row with ok/warn/bad tones, today / scenario / change table (what-if), study table, "
     "charts (BarChart, LineChart), callouts (assumptions, not assessed, light load), recommendations with "
     "'Try' and 'Apply N to the network' buttons, 'Map: <overlay>' buttons."),
    ("Findings panel", "The study's violations in the platform Finding shape (rule id, severity, message); a what-if "
     "shows only the new ones; click = fly to the element."),
    ("Approval card", "apply_study_recommendation shows what will change and what is skipped; nothing changes "
     "before approval; undo restores the network."),
    ("Compare card", "compare_studies: figures as rows, studies as columns."),
    ("Playwright (director mode)", "?uiHook=1 exposes window.gridplanUi.apply(actions) so walkthroughs and "
     "screenshots replay show_overlay / clear_overlay."),
]

# --------------------------------------------------------------------------------------------- checks
SCENARIO_SCHEMA = json.loads((ROOT / "docs" / "contracts" / "scenario.schema.json").read_text(encoding="utf-8"))
_validator = Draft202012Validator(SCENARIO_SCHEMA)


def check_edits(edits: list[dict[str, Any]] | None) -> str:
    if not edits:
        return ""
    sent = json.loads(json.dumps(edits))
    for e in sent:  # the app geocodes a place name to lonlat before the request (tools._locate_places)
        for key in ("at", "target"):
            place = (e.get(key) or {}).get("place")
            if isinstance(place, dict) and "lonlat" not in place:
                place["lonlat"] = [77.27, 28.71]
    errors = [e.message for e in _validator.iter_errors({"name": "x", "edits": sent})]
    return "; ".join(errors[:2])


def planner_route(item: dict[str, Any]) -> str:
    """What the app's built-in (no-AI) planner does with the question, compared with what it should do."""
    if _study_intent is None:
        return "not checked (backend not importable)"
    text = item["question"]
    got = _study_intent(text, text.lower())
    tool = item["tool"]
    if got is None:
        return "No - the AI agent (engineer specialist) handles it"
    name, args = got
    if name == "run_study":
        desc = f"run_study({args['study_type']})"
    elif name == "what_if":
        studies = args.get("studies") or (["der_impact"] if any(
            e.get("op") == "add_der" for e in args["scenario"]["edits"]) else ["powerflow"])  # fmt: skip
        desc = f"what_if({', '.join(studies)})"
    else:
        desc = name
    expected_studies = item["studies"]
    if tool.startswith("run_study") and name == "run_study" and args["study_type"] in expected_studies:
        return f"Yes - {desc}"
    if tool == "what_if" and name == "what_if":
        want = set(expected_studies)
        have = set(re.findall(r"[a-z_0-9]+", desc.split("(", 1)[1]))
        if want <= have:
            return f"Yes - {desc}"
        return f"Partly - {desc}; the AI agent adds {', '.join(sorted(want - have))}"
    if tool == name:
        return f"Yes - {desc}"
    if name == "run_study" and tool == "what_if":
        return f"Differently - no-AI mode runs {desc} on today's network (the change is ignored); the AI agent " \
               f"runs the what_if"
    return f"Differently - no-AI mode runs {desc}; the AI agent uses {tool}"


# --------------------------------------------------------------------------------------------- workbook
HEAD_FILL = PatternFill("solid", fgColor="1F3864")
HEAD_FONT = Font(bold=True, color="FFFFFF")
WRAP = Alignment(wrap_text=True, vertical="top")
THIN = Border(*(Side(style="thin", color="D0D7E2"),) * 4)
COLS = [
    ("ID", 9), ("Question (ask it like this)", 48), ("Theme", 16), ("Study type(s)", 22), ("Agent tool call", 18),
    ("Scenario edits (what-if DSL)", 42), ("Options", 26), ("Built-in planner (no-AI mode)", 30),
    ("What the answer tells you", 44), ("Map overlay (colouring)", 46), ("Map markers & labels", 34),
    ("Chat card", 46), ("Other views", 34), ("Rule ids that can fire", 34), ("Recommendation / apply to network", 34),
    ("Data used & assumptions", 40), ("Typical run time (real feeder)", 16), ("Notes & limits", 36),
]


def _join(shown: list[tuple[str, dict[str, str]]], key: str) -> str:
    if len(shown) == 1:
        return shown[0][1][key]
    return "\n".join(f"[{name}] {facts[key]}" for name, facts in shown)


def row_for(prefix: str, n: int, item: dict[str, Any]) -> list[Any]:
    st = item["studies"]
    bad = check_edits(item["edits"])
    if bad:
        raise SystemExit(f"{prefix}-{n:02d}: scenario does not match the contract: {bad}")
    shown = views(st, item["tool"])
    runtime = " + ".join(facts["runtime"] for _, facts in shown)
    return [
        f"{prefix}-{n:02d}", item["question"], item["theme"], ", ".join(st), item["tool"],
        json.dumps(item["edits"], ensure_ascii=False) if item["edits"] else "",
        json.dumps(item["options"], ensure_ascii=False) if item["options"] else "",
        planner_route(item), item["answer"], _join(shown, "overlay"), _join(shown, "markers"), _join(shown, "card"),
        _join(shown, "other"), _join(shown, "rules"), _join(shown, "apply"), _join(shown, "assumptions"), runtime,
        item["notes"],
    ]  # fmt: skip


def style_sheet(ws: Any, widths: list[int], name: str, header_row: int = 1) -> None:
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for cell in ws[header_row]:
        cell.fill, cell.font, cell.alignment, cell.border = HEAD_FILL, HEAD_FONT, WRAP, THIN
    for row in ws.iter_rows(min_row=header_row + 1):
        for cell in row:
            cell.alignment, cell.border = WRAP, THIN
    ws.freeze_panes = ws.cell(row=header_row + 1, column=3 if len(widths) > 6 else 2)
    ref = f"A{header_row}:{get_column_letter(len(widths))}{ws.max_row}"
    table = Table(displayName=re.sub(r"\W", "_", name)[:30], ref=ref)
    table.tableStyleInfo = TableStyleInfo(name="TableStyleLight9", showRowStripes=True)
    ws.add_table(table)


def question_sheet(wb: Workbook, title: str, prefix: str, items: list[dict[str, Any]], intro: str) -> int:
    ws = wb.create_sheet(title[:31])
    ws.append([intro])
    ws["A1"].font = Font(italic=True, color="44546A")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)
    ws.row_dimensions[1].height = 48
    ws["A1"].alignment = WRAP
    ws.append([c for c, _ in COLS])
    for n, item in enumerate(items, 1):
        ws.append(row_for(prefix, n, item))
    style_sheet(ws, [w for _, w in COLS], f"T_{prefix}", header_row=2)
    return len(items)


def simple_sheet(wb: Workbook, title: str, header: list[tuple[str, int]], rows: list[Any], tname: str) -> None:
    ws = wb.create_sheet(title)
    ws.append([h for h, _ in header])
    for r in rows:
        ws.append(list(r))
    style_sheet(ws, [w for _, w in header], tname)


PREFIX = {"powerflow": "PF", "load_growth": "LG", "der_impact": "DER", "hosting_capacity": "HC",
          "capacitor_placement": "CAP", "protection_adequacy": "PROT", "bess_siting": "BESS", "losses_energy": "LOSS",
          "contingency_n1": "N1", "voltage_regulation": "REG", "unbalance": "UNB", "harmonics": "HARM",
          "reliability": "REL", "protection_coordination": "TCC", "arc_flash": "AF", "motor_starting": "MOT",
          "yearly_energy": "YR", "microgrid_island": "ISL"}  # fmt: skip


def build() -> Path:
    wb = Workbook()
    readme = wb.active
    readme.title = "README"
    counts: dict[str, int] = {}
    for st in ORDER:
        counts[st] = question_sheet(
            wb, st, PREFIX[st], QUESTIONS[st],
            f"{STUDY[st]['title']}: {STUDY[st]['answers']}  Method: {STUDY[st]['method']}  Example on {FEEDER}: "
            f"{STUDY[st]['example']}",
        )
    counts["mixed"] = question_sheet(
        wb, "mixed (several studies)", "MIX", MIXED,
        "Questions that need more than one study type. A change + an engineering question = ONE what_if with "
        "studies [powerflow or der_impact, <study>...]: the chat shows the today/scenario card and one card per "
        "study, and the map opens on the last study's overlay. Other rows chain steps (run -> apply, two what-ifs "
        "-> compare).",
    )
    counts["substation"] = question_sheet(
        wb, "substation (several feeders)", "SUB", SUBSTATION,
        "Questions about several feeders of one substation: the agent sends substation=<code or name>; the feeders "
        "are joined at the substation bus, results come per feeder, and N-1 can backfeed across feeders through "
        "ties. The map shows one feeder at a time.",
    )

    simple_sheet(wb, "study types", [
        ("Study type", 22), ("What it answers", 44), ("Method (OpenDSS)", 50), ("Primary map overlay", 46),
        ("Markers", 34), ("Chat card", 50), ("Rule ids", 36), ("Apply to network", 34), ("Assumptions", 46),
        ("Run time (RVSD)", 14), (f"Example result ({FEEDER})", 50), ("Questions", 10),
    ], [(st, STUDY[st]["answers"], STUDY[st]["method"], STUDY[st]["overlay"], STUDY[st]["markers"],
         STUDY[st]["card"], STUDY[st]["rules"], STUDY[st]["apply"], STUDY[st]["assumptions"], STUDY[st]["runtime"],
         STUDY[st]["example"], counts[st]) for st in ORDER], "T_types")  # fmt: skip
    simple_sheet(wb, "scenario operations", [
        ("Op", 18), ("Fields", 44), ("What it does in OpenDSS", 50), ("Apply to stored network?", 30),
        ("Say it like", 40),
    ], OPS, "T_ops")
    simple_sheet(wb, "overlays & legends", [
        ("Overlay", 16), ("Legend title", 28), ("Unit", 16), ("Scale", 12), ("Colour stops", 50), ("Produced by", 40),
    ], VIS_ROWS, "T_overlays")
    simple_sheet(wb, "how results are shown", [("View", 24), ("What you see", 110)], UI_ROWS, "T_views")
    simple_sheet(wb, "not supported yet", [("Question", 50), ("Area", 16), ("Why / workaround", 90)], NOT_SUPPORTED,
                 "T_unsupported")

    total = sum(counts.values())
    routed = 0
    for st in ORDER:
        routed += sum(planner_route(i).startswith(("Yes", "Partly")) for i in QUESTIONS[st])
    routed += sum(planner_route(i).startswith(("Yes", "Partly")) for i in MIXED)
    routed += sum(planner_route(i).startswith(("Yes", "Partly")) for i in SUBSTATION)
    lines = [
        ("Gridwright Study - what-if and study question catalogue", ""),
        ("Phases", "Includes phases 6-10 (2026-12-13): EV and load profiles, cost / benefit, MAIFI and customers, "
                   "spectra per class, protection coordination, arc flash, motor starting, yearly energy, microgrids, "
                   "several feeders, PV / battery / generator devices that can be applied."),
        ("Built", "2026-12-13 by tools/question_catalogue.py (re-run it after a change; do not edit by hand)"),
        ("Questions", f"{total} in {len(ORDER)} study sheets + the several-studies and substation sheets; "
                      f"{routed} are also routed by the "
                      "built-in planner without an AI model"),
        ("Example feeder", f"{FEEDER} ({PLACE} area). Ids such as CB-13664, HTC-2192 are from it; use your own "
                           "feeder's ids or names. N47, SW-7, REG-1, CAP-6, DT-1234 are placeholders."),
        ("How to ask", "Type the question in the chat with the feeder open on the map (or name the feeder). The "
                       "agent picks the tool; numbers are carried as said (1 MW = 1000 kW, +20 % = x1.2)."),
        ("Agent tool call", "run_study (study on today's network), what_if (scenario edits + studies on the changed "
                            "network), apply_study_recommendation (approval needed), compare_studies, "
                            "show_study_overlay."),
        ("Built-in planner", "'Yes' = the app answers it even with no AI model configured (fixed rules); 'Partly' = "
                             "the rule runs some of the studies; 'No' = the AI agent handles it. Checked by running "
                             "the planner on each question."),
        ("Scenario edits", "Validated against gridwright-study/docs/contracts/scenario.schema.json when this file is "
                           "built. Places are geocoded by the app."),
        ("Visualisation", "Every answer has: a map overlay (colours), markers, a chat card, the findings panel for "
                          "violations, and the legend with the study's table. See 'overlays & legends' and 'how "
                          "results are shown'."),
        ("Assumptions", "Missing data is filled from gridwright-study/defaults/assumptions.yaml and every default is "
                        "listed in the result; the agent says how many were used."),
        ("Sheets", "One per study type, 'mixed (several studies)', 'substation (several feeders)', "
                   "'study types' (overview), 'scenario operations', "
                   "'overlays & legends', 'how results are shown', 'not supported yet'."),
    ]
    for a, b in lines:
        readme.append([a, b])
    readme.column_dimensions["A"].width = 22
    readme.column_dimensions["B"].width = 130
    readme["A1"].font = Font(bold=True, size=14, color="1F3864")
    for row in readme.iter_rows(min_row=2):
        row[0].font = Font(bold=True)
        for c in row:
            c.alignment = WRAP
    OUT.parent.mkdir(parents=True, exist_ok=True)
    wb.save(OUT)
    print(f"{OUT} - {total} questions, {routed} routed by the built-in planner")
    return OUT


if __name__ == "__main__":
    build()
