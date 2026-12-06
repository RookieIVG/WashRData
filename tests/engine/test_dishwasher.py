"""Dishwasher: end of the run, phases and remaining time, on real runs.

tests/fixtures/dishwasher.json holds four Eco 50 and one Quick 65 of one
machine, with the time the appliance itself reported the program finished
(`finished_s`). The machine draws 1 W when off and 3-4 W while switched on,
also through two hours of drying after the last pumping.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from engine import PRESETS, CycleDetector, CycleRecord, DeviceType, EventKind, Tracker
from engine.dishwasher import heat_ends, label, remaining
from engine.evaluation import evaluate
from engine.phases import Phase, cycle_segments, segments, windows

from .sim import HOUR, MIN, play

DISHWASHER = PRESETS[DeviceType.DISHWASHER]
WASHER = PRESETS[DeviceType.WASHER]
_DATA = json.loads((Path(__file__).parent.parent / "fixtures" / "dishwasher.json").read_text())
FINISHED = [c["finished_s"] for c in _DATA["cycles"]]
# One day apart, so that every run has its own id.
CYCLES = [
    replace(c, start=i * 86_400.0, end=i * 86_400.0 + c.duration())
    for i, c in enumerate(CycleRecord.from_dict(d) for d in _DATA["cycles"])
]
ECO = [c for c in CYCLES if c.program == "Eco 50"]
ORDER = [Phase.PREWASH, Phase.HEATING, Phase.CLEANING, Phase.FINAL_RINSE, Phase.DRYING]


def curve(cycle: CycleRecord) -> list[tuple[float, float]]:
    """The run as (duration, watts), switched off (1 W) before and after."""
    pts = [*cycle.trace, (cycle.duration(), 1.0)]
    steps = [(pts[i + 1][0] - pts[i][0], pts[i][1]) for i in range(len(pts) - 1)]
    return [(30 * MIN, 1.0), *steps, (HOUR, 1.0)]


@pytest.mark.parametrize(("cycle", "finished"), zip(CYCLES, FINISHED, strict=True), ids=lambda x: str(x)[:12])
def test_run_ends_when_the_appliance_reports_finished(cycle, finished) -> None:
    """Drying at 3-4 W lies between stop and start power: it belongs to the run."""
    run = play(CycleDetector(DISHWASHER), curve(cycle), on_change_only=True)
    assert run.kinds() == [EventKind.STARTED, EventKind.FINISHED]
    done = run.of(EventKind.FINISHED)[0].cycle
    assert done is not None and not done.interrupted
    assert done.duration() == pytest.approx(finished, abs=MIN)


def test_washer_settings_would_end_it_during_drying() -> None:
    """Why the dishwasher has its own type: as a washer the run ends in the drying phase."""
    run = play(CycleDetector(WASHER), curve(ECO[0]), on_change_only=True)
    first = run.of(EventKind.FINISHED)[0].cycle
    assert first is not None and first.duration() < 2.2 * HOUR < ECO[0].duration()


@pytest.mark.parametrize("cycle", CYCLES, ids=lambda c: c.program)
def test_phases_of_a_real_run(cycle) -> None:
    segs = segments(label(windows(cycle.trace, cycle.duration())))
    assert [s.phase for s in segs] == ORDER
    drying = segs[-1]
    # Drying: the long quiet tail, about half of an Eco run.
    assert drying.end_s - drying.start_s >= (2 * HOUR if cycle.program == "Eco 50" else 50 * MIN)
    assert cycle_segments(cycle, False, dishwasher=True) == segs


def test_final_rinse_from_the_references() -> None:
    """A program with three heating groups: while the second one runs, it is
    heating, not the final rinse, once the references say so."""
    cycle = ECO[0]
    means = windows(cycle.trace, 110 * MIN)
    assert label(means)[-1] == Phase.FINAL_RINSE
    assert label(means, expected=3)[-1] == Phase.HEATING


def test_heating_groups_end_at_the_same_distance_from_the_end() -> None:
    ends = [heat_ends(c) for c in ECO]
    assert all(len(e) == 2 for e in ends)
    assert max(e[1] for e in ends) - min(e[1] for e in ends) < MIN
    assert max(e[0] for e in ends) - min(e[0] for e in ends) < 8 * MIN


@pytest.mark.parametrize("index", range(len(ECO)))
def test_remaining_time_after_the_first_heating(index) -> None:
    """Leave one out: from the end of the main wash heating on, the remaining
    time is within 8 minutes, from the final rinse on within 2."""
    cycle = ECO[index]
    refs = [heat_ends(c) for i, c in enumerate(ECO) if i != index]
    assert remaining(windows(cycle.trace, 20 * MIN), 20 * MIN, refs) is None
    for minute in range(40, int(cycle.duration() // MIN), 5):
        left = remaining(windows(cycle.trace, minute * MIN), minute * MIN, refs)
        assert left is not None
        error = abs(left - (cycle.duration() - minute * MIN))
        assert error <= (2 * MIN if minute >= 125 else 8 * MIN), minute


def test_tracker_live_phase_and_remaining_time() -> None:
    tracker = Tracker(DISHWASHER, programs=["Eco 50"], history=list(ECO[1:]))
    target = ECO[0]
    start = 10_000_000.0
    seen: dict[str, float | None] = {}
    for t, w in target.trace:
        tracker.update(start + t, w)
        if tracker.phase is not None:
            left = tracker.match.remaining_s if tracker.match else None
            seen.setdefault(tracker.phase.value, None)
            if left is not None:
                seen[tracker.phase.value] = left - (target.duration() - t)
    assert list(seen) == [p.value for p in ORDER]
    assert tracker.match is not None and tracker.match.program == "Eco 50"
    assert abs(seen["drying"] or HOUR) < 2 * MIN


def test_evaluation_uses_the_heating_anchors() -> None:
    evaluation = evaluate(list(ECO), ["Eco 50"], dishwasher=True)
    assert len(evaluation.cycles) == len(ECO)
    late = [r for r in evaluation.remaining if r.progress and r.progress >= 0.5]
    assert late and all(r.mean_abs_error_s is not None and r.mean_abs_error_s < 3 * MIN for r in late)
