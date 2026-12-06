"""Cycles from a stored power history, for a device set up after the runs.

Home Assistant's recorder keeps the power sensor's history (ten days by
default). Replayed through a fresh detector with the device's settings, it
gives the same cycles as live detection would have; the recorder stores
changes only, as plugs that report on change do, so the replay ticks in
between like the adapter.
"""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy

from .appliance import valid_program
from .detector import CycleDetector
from .learning import LearnedStats
from .model import CycleRecord, DetectorConfig, EventKind

TICK_S = 30.0


def replay_history(
    config: DetectorConfig,
    samples: Sequence[tuple[float, float | None]],
    until: float,
    learned: LearnedStats | None = None,
) -> list[CycleRecord]:
    """Finished cycles in `samples` (timestamp, watts or None), oldest first.

    A cycle still open at `until` is left out: live detection has it.
    """
    detector = CycleDetector(config)
    if learned is not None:
        detector.learned = deepcopy(learned)
    found: dict[float, CycleRecord] = {}
    last: float | None = None

    def collect(events: list) -> None:
        for event in events:
            # A resumed cycle finishes again later, under the same start.
            if event.kind == EventKind.FINISHED and event.cycle is not None:
                found[event.cycle.start] = event.cycle

    for ts, watts in samples:
        if ts >= until:
            break
        if last is not None:
            t = last + TICK_S
            while t < ts:
                collect(detector.tick(t))
                t += TICK_S
        collect(detector.update(ts, watts))
        last = ts
    if last is not None:
        t = last + TICK_S
        while t < until:
            collect(detector.tick(t))
            t += TICK_S
    return sorted(
        (c for c in found.values() if c.end is not None and c.end <= until and c is not detector.cycle),
        key=lambda c: c.start,
    )


# The appliance may report its program a little after the power rises.
PROGRAM_LEAD_S = 600.0


def program_during(states: Sequence[tuple[float, str]], cycle: CycleRecord) -> str | None:
    """The program the appliance reported for a cycle, from the program
    entity's history (oldest first): the first one set soon after the start,
    else the one held at the start."""
    assert cycle.end is not None
    held: str | None = None
    for ts, state in states:
        if ts <= cycle.start:
            held = state if valid_program(state) else None
        elif ts < min(cycle.end, cycle.start + PROGRAM_LEAD_S):
            if valid_program(state):
                return state
        else:
            break
    return held
