"""Cycles found in a stored power history, as the recorder keeps it (changes only)."""

from __future__ import annotations

import pytest

from engine import PRESETS, DeviceType, Tracker
from engine.importer import replay_history

from .test_dishwasher import CYCLES, FINISHED

DISHWASHER = PRESETS[DeviceType.DISHWASHER]
DAY = 86_400.0
BASE = 1_800_000_000.0


def history() -> list[tuple[float, float | None]]:
    """The five real runs one day apart, off (1 W) in between, as recorded state changes."""
    samples: list[tuple[float, float | None]] = [(BASE - DAY, 1.0)]
    for i, cycle in enumerate(CYCLES):
        start = BASE + i * DAY
        samples += [(start + t, w) for t, w in cycle.trace]
        samples.append((start + cycle.duration(), 1.0))
    return samples


def test_replay_finds_every_run() -> None:
    found = replay_history(DISHWASHER, history(), BASE + len(CYCLES) * DAY)
    assert [c.start for c in found] == [BASE + i * DAY for i in range(len(CYCLES))]
    for cycle, finished in zip(found, FINISHED, strict=True):
        assert cycle.duration() == pytest.approx(finished, abs=60)
        assert not cycle.interrupted and cycle.program is None


def test_a_run_still_going_is_left_to_live_detection() -> None:
    until = BASE + 4 * DAY + 30 * 60
    found = replay_history(DISHWASHER, history(), until)
    assert len(found) == 4


def test_import_skips_runs_already_stored() -> None:
    tracker = Tracker(DISHWASHER)
    found = replay_history(DISHWASHER, history(), BASE + len(CYCLES) * DAY)
    tracker.history.append(found[2])
    assert tracker.import_cycles(found) == 4
    assert [c.start for c in tracker.history] == sorted(c.start for c in found)
    assert tracker.detector.cycle_count == 4
    assert tracker.import_cycles(replay_history(DISHWASHER, history(), BASE + len(CYCLES) * DAY)) == 0
