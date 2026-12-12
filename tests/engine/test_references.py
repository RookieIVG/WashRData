"""Remaining time after heating from more references than the curves use.

tests/fixtures/washer_odd_references.json: eleven real runs labelled
Pflegeleicht 30/40, eight regular ones (124-133 min from the end of heating
to the end), then two shorter ones and one labelled by hand that was most
likely a 60 degree wash. The five curve references were the three odd runs
and two regular ones, so the median put a regular run about 25 minutes too
short.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine import PRESETS, CycleRecord, DeviceType, Tracker
from engine.evaluation import REFS_PER_PROGRAM, TIMING_REFS_PER_PROGRAM, evaluate
from engine.phases import heating_to_end

FIXTURE = Path(__file__).parent.parent / "fixtures" / "washer_odd_references.json"
CYCLES = [CycleRecord.from_dict(c) for c in json.loads(FIXTURE.read_text())["cycles"]]
PROGRAM = "Pflegeleicht 30/40"
WASHER = PRESETS[DeviceType.WASHER]
MIN = 60.0


def test_timing_uses_more_references_than_the_curves() -> None:
    tracker = Tracker(WASHER, programs=[PROGRAM], history=list(CYCLES))
    assert len(tracker.references()[PROGRAM]) == REFS_PER_PROGRAM
    assert len(tracker.timing_references()[PROGRAM]) == TIMING_REFS_PER_PROGRAM
    # The odd runs are the newest, the hand label first: all five curve references but two.
    assert sum(heating_to_end(c) < 110 * MIN for c in tracker.references()[PROGRAM]) == 3


def test_a_regular_run_gets_its_remaining_time_despite_odd_references() -> None:
    target = CYCLES[3]
    tracker = Tracker(WASHER, programs=[PROGRAM], history=[c for c in CYCLES if c is not target])
    start = 10_000_000.0
    after_heating = []
    for t, w in target.trace:
        tracker.update(start + t, w)
        match = tracker.match
        if match and match.program == PROGRAM and match.remaining_s is not None and t > target.duration() / 2:
            after_heating.append(match.remaining_s - (target.duration() - t))
    assert after_heating
    assert max(abs(e) for e in after_heating) < 8 * MIN


def test_evaluation_of_regular_runs() -> None:
    evaluation = evaluate(CYCLES, [PROGRAM])
    regular = [e for e in evaluation.cycles if 140 * MIN < e.duration_s < 160 * MIN]
    assert len(regular) == 8
    for e in regular:
        assert e.remaining_error(0.75) == pytest.approx(0, abs=8 * MIN)
