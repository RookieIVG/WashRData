"""What a dishwasher is doing right now, from its power alone.

Found on a real dishwasher (tests/fixtures/dishwasher.json, four Eco 50 and
one Quick 65): the pump draws 20-50 W, the heater about 2 kW in blocks of
5-15 minutes, and the machine sits at 3-4 W while it is switched on, also
through a drying phase of one to two and a half hours after the last
pumping. Switched off it draws 1 W, which is where a run ends.

A run pumps first (prewash), heats for the main wash, cleans with the pump,
rinses, heats again for the final rinse and then dries. Heating blocks less
than six minutes apart belong together (a quick program heats in bursts).
Which heating group is the final rinse is known from the references of the
program (an intensive program may heat its prewash too); without them the
second group is taken.

The ends of the heating groups are also anchors for the remaining time:
from the end of the final rinse heating to the end, all four Eco 50 runs
took 145 minutes, to the minute; from the end of the main wash heating 228
to 235. The alignment of the curves cannot place a running cycle within the
long, flat drying phase, so these anchors carry the remaining time.
"""

from __future__ import annotations

from collections.abc import Sequence
from statistics import median

from .model import CycleRecord
from .phases import WINDOW_S, Phase, windows

HEATING_W = 1000.0
# Below this the machine is idle or drying; the pump draws more.
PUMP_W = 8.0
# Heating windows at most this far apart are one group.
GROUP_GAP_WINDOWS = 18
# Drying: this many quiet windows in a row after the final rinse heating ...
DRY_WINDOWS = 6
# ... or this many after any heating, when no final rinse was seen.
DRY_WINDOWS_UNSURE = 45
# The heating group of the final rinse when the program's references do not tell.
DEFAULT_GROUPS = 2


def heat_groups(means: Sequence[float]) -> list[tuple[int, int]]:
    """(first, last) window index of each group of heating windows."""
    groups: list[tuple[int, int]] = []
    for i, m in enumerate(means):
        if m < HEATING_W:
            continue
        if groups and i - groups[-1][1] <= GROUP_GAP_WINDOWS:
            groups[-1] = (groups[-1][0], i)
        else:
            groups.append((i, i))
    return groups


def drying_start(means: Sequence[float], groups: Sequence[tuple[int, int]], expected: int) -> int | None:
    """First window of the drying phase, None while the machine still works.

    Drying starts with the first long quiet stretch after the final rinse
    heating; short pump or fan bursts and the door opening within it do not
    end it again.
    """
    if not groups:
        return None
    final = len(groups) >= expected
    need = DRY_WINDOWS if final else DRY_WINDOWS_UNSURE
    quiet = 0
    for i in range(groups[-1][1] + 1, len(means)):
        quiet = quiet + 1 if means[i] < PUMP_W else 0
        if quiet >= need:
            return i - quiet + 1
    return None


def label(means: Sequence[float], expected: int | None = None) -> list[Phase]:
    """A phase per window; `expected` is the number of heating groups of the program."""
    expected = expected or DEFAULT_GROUPS
    dry = drying_start(means, heat_groups(means), expected)
    groups = heat_groups(means[:dry] if dry is not None else means)
    phases: list[Phase] = []
    for i in range(len(means)):
        if dry is not None and i >= dry:
            phases.append(Phase.DRYING)
            continue
        done = [k for k, (a, _) in enumerate(groups) if a <= i]
        if not done:
            phases.append(Phase.PREWASH)
            continue
        k = done[-1]
        # Once drying, the last group was the final rinse whatever was expected.
        final = k == len(groups) - 1 and k > 0 if dry is not None else k >= expected - 1
        if final:
            phases.append(Phase.FINAL_RINSE)
        elif i <= groups[k][1]:
            phases.append(Phase.HEATING)
        else:
            phases.append(Phase.CLEANING)
    return phases


def heat_ends(cycle: CycleRecord) -> list[float]:
    """Seconds from the end of each heating group to the end of a finished run."""
    means = windows(cycle.trace, cycle.duration())
    dry = drying_start(means, heat_groups(means), DEFAULT_GROUPS)
    groups = heat_groups(means[:dry] if dry is not None else means)
    return [cycle.duration() - (b + 1) * WINDOW_S for _, b in groups]


def expected_groups(references: Sequence[Sequence[float]]) -> int | None:
    """Heating groups of a program, from its references' heat_ends."""
    counts = [len(r) for r in references if r]
    return round(median(counts)) if counts else None


def remaining(
    means: Sequence[float], elapsed_s: float, references: Sequence[Sequence[float]]
) -> float | None:
    """Remaining seconds after a heating group, from the references' time from
    the end of the same group to the end; None before the first heating is over."""
    groups = heat_groups(means)
    # A group is closed once no heating followed for the gap: until then it
    # may go on (heating in bursts), and the previous group is the anchor.
    if groups and len(means) - 1 - groups[-1][1] <= GROUP_GAP_WINDOWS:
        groups = groups[:-1]
    if not groups:
        return None
    k = len(groups) - 1
    times = [r[k] for r in references if len(r) > k]
    if not times:
        return None
    since = elapsed_s - (groups[k][1] + 1) * WINDOW_S
    return max(0.0, median(times) - since)
