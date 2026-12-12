"""Labelled washes that do not fit their program, on real runs.

tests/fixtures/washer_super_speed.json: three Super Speed 30 (8-11 min
heating, 0.39-0.46 kWh) and three Super Speed 40 (16-20 min, 0.60-0.78 kWh).
On the reporting machine two Super Speed 30 had been labelled 40.

tests/fixtures/washer_short_heating.json: the same machine a month later,
four Pflegeleicht 30/40 (about 145 min) and four Super Speed 40, the last of
them heating only 12 minutes in 65 minutes.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from engine import CycleRecord
from engine.plausibility import Suspicion, heating_s, suspicious

from .test_energy import CYCLES

MIN = 60.0
DAY = 86_400.0
FIXTURE = Path(__file__).parent.parent / "fixtures" / "washer_short_heating.json"
LATER = [
    replace(c, start=c.start + 10 * DAY, end=(c.end or 0.0) + 10 * DAY)
    for c in map(CycleRecord.from_dict, json.loads(FIXTURE.read_text())["cycles"])
]


def test_correct_labels_raise_nothing() -> None:
    assert suspicious(CYCLES) == {}


def test_a_wrong_label_is_pointed_out_with_the_better_program() -> None:
    wrong = next(c for c in CYCLES if c.program == "Super Speed 30")
    cycles = [replace(c, program="Super Speed 40") if c is wrong else c for c in CYCLES]
    found = suspicious(cycles)
    assert list(found) == [wrong.id]
    assert found[wrong.id].program == "Super Speed 40"
    assert found[wrong.id].better == "Super Speed 30"


def test_a_program_needs_three_other_runs() -> None:
    two = [c for c in CYCLES if c.program == "Super Speed 40"][:2]
    odd = replace(next(c for c in CYCLES if c.program == "Super Speed 30"), program="Super Speed 40")
    assert suspicious([*two, odd]) == {}


def test_heating_time_of_real_runs() -> None:
    for c in CYCLES:
        heat = heating_s(c)
        if c.program == "Super Speed 30":
            assert 6 * MIN < heat < 12 * MIN
        else:
            assert 14 * MIN < heat < 26 * MIN


def test_the_better_program_runs_about_as_long() -> None:
    """Energy and heating alone matched the 145-minute Pflegeleicht; the run
    took 65 minutes, like the Super Speed 30 it fits."""
    odd = LATER[-1]
    found = suspicious([*CYCLES, *LATER])
    assert list(found) == [odd.id]
    assert found[odd.id] == Suspicion("Super Speed 40", "Super Speed 30")
