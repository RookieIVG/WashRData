"""Detector, program library, cycle history and matcher of one appliance."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .appliance import program_name, valid_program
from .bursts import cut_turns
from .detector import CycleDetector
from .dishwasher import expected_groups, heat_ends
from .dishwasher import label as dish_label
from .dishwasher import remaining as dish_remaining
from .drying import cooling_time, remaining_while_cooling
from .evaluation import TIMING_REFS_PER_PROGRAM, select_references
from .matching import MatchResult, ProgramMatcher, _Snapshot, resample
from .model import TRUSTED_SOURCES, CycleRecord, DetectorConfig, Event, EventKind, LabelSource, State
from .phases import WINDOW_S, Phase, cycle_segments, heating_to_end, label, remaining_after_heating, windows
from .split import split_cycle

KEEP_RECENT = 50
KEEP_LABELLED_PER_PROGRAM = 10
# Recognised programs with at least this confidence hold off the end while
# they still have this much to go.
HOLD_CONFIDENCE = 0.5
HOLD_MIN_REMAINING_S = 600.0

CURRENT = "current"
LAST = "last"


@dataclass
class ProgramAccuracy:
    cycles: int = 0
    hits: int = 0
    # Misses where recognition named the right program, but not surely enough to label it.
    unsure: int = 0

    @property
    def rate(self) -> float | None:
        return self.hits / self.cycles if self.cycles else None


@dataclass(frozen=True)
class Accuracy:
    total: ProgramAccuracy
    programs: dict[str, ProgramAccuracy]


class Tracker:
    """Everything WashRData knows about one appliance, without Home Assistant.

    Programs are names. A program's references are its most recent labelled
    cycles (manual labels first). Labelling a finished cycle, by hand or
    automatically after a confident match, is how programs are learnt.
    """

    def __init__(
        self,
        config: DetectorConfig,
        detector: CycleDetector | None = None,
        programs: list[str] | None = None,
        history: list[CycleRecord] | None = None,
    ) -> None:
        self.detector = detector or CycleDetector(config)
        self.programs: list[str] = list(programs or [])
        # Program keys reported by the appliance -> program name (engine/appliance.py).
        self.program_aliases: dict[str, str] = {}
        self.history: list[CycleRecord] = list(history or [])
        self.match: MatchResult | None = None
        self._matcher: ProgramMatcher | None = None
        self._matcher_cycle: str | None = None
        self._checkpoint: _Snapshot | None = None
        # Per-reference times (cooling, heating to end), computed once.
        self._ref_cache: dict[tuple[str, str], float | None] = {}
        # Phase of the running cycle and its labels, updated once per window.
        self.phase: Phase | None = None
        self._phases: list[Phase] = []
        self._phase_key: tuple[str, int] | None = None

    @property
    def config(self) -> DetectorConfig:
        return self.detector.config

    @property
    def cycle(self) -> CycleRecord | None:
        return self.detector.cycle

    @property
    def last_cycle(self) -> CycleRecord | None:
        return self.history[-1] if self.history else None

    @property
    def state(self) -> State:
        return self.detector.state

    # -- samples ---------------------------------------------------------

    def update(self, ts: float, power: float | None) -> list[Event]:
        return self._after(ts, self.detector.update(ts, power))

    def tick(self, ts: float) -> list[Event]:
        return self._after(ts, self.detector.tick(ts))

    def _after(self, ts: float, events: list[Event]) -> list[Event]:
        out: list[Event] = []
        for event in events:
            if event.kind == EventKind.FINISHED and event.cycle is not None:
                self._on_finished(event.cycle)
            elif event.kind == EventKind.RESUMED and event.cycle is not None:
                self.history = [c for c in self.history if c.start != event.cycle.start]
            out.append(event)

        cycle = self.detector.cycle
        if cycle is None:
            self.match = None
            self.phase = None
            self.detector.hold_end = False
            return out
        phases = self._phases_of(cycle, ts)

        matcher = self._matcher_for(cycle)
        if self.detector.state == State.PAUSED:
            if self._checkpoint is None:
                self._checkpoint = matcher.snapshot()
        else:
            self._checkpoint = None
        matcher.update(cycle, ts)
        forced = cycle.program if cycle.program_source in TRUSTED_SOURCES else None
        previous = self.match.program if self.match else None
        self.match = matcher.result(cycle.duration(ts), forced, self.config.show_confidence)
        if self.config.dishwasher and self.match and self.match.program:
            self.match = self._dish_match(self.match, cycle, ts)
        elif self.config.sensor_drying and self.match and self.match.program:
            self.match = self._drying_match(self.match, cycle, ts)
        elif self.match and self.match.program:
            self.match = self._washing_match(self.match, cycle, ts, phases)
        if self.match and self.match.program and self.match.program != previous:
            out.append(Event(EventKind.PROGRAM_DETECTED, ts, cycle))
        self.detector.hold_end = bool(
            self.match
            and self.match.program
            and self.match.confidence >= HOLD_CONFIDENCE
            and (self.match.remaining_s or 0.0) >= HOLD_MIN_REMAINING_S
        )
        return out

    def _drying_match(self, match: MatchResult, cycle: CycleRecord, ts: float) -> MatchResult:
        """A dryer gets a remaining time only once it cools down (engine/drying.py)."""
        assert match.program is not None
        elapsed = cycle.duration(ts)
        times = self._cooling_times(match.program)
        remaining = remaining_while_cooling(resample(cycle.trace, elapsed), elapsed, times)
        return replace(
            match,
            remaining_s=remaining,
            expected_duration_s=elapsed + remaining if remaining is not None else None,
            phase="drying" if remaining is None else "cooling",
        )

    def _dish_match(self, match: MatchResult, cycle: CycleRecord, ts: float) -> MatchResult:
        """After a heating group the remaining time comes from the references'
        time from the end of that group to the end (engine/dishwasher.py)."""
        assert match.program is not None
        elapsed = cycle.duration(ts)
        remaining = dish_remaining(windows(cycle.trace, elapsed), elapsed, self.heat_ends(match.program))
        if remaining is None:
            return match
        return replace(match, remaining_s=remaining, expected_duration_s=elapsed + remaining)

    def heat_ends(self, program: str | None) -> list[list[float]]:
        """Per reference of a dishwasher program: time from each heating group's end to the end."""
        if program is None:
            return []
        out = []
        # Groups are matched by their number, so variants of a program with
        # more or fewer heating groups must not outvote each other: the
        # curve references, not more.
        for c in self.references().get(program, []):
            key = ("heat_ends", c.id)
            if key not in self._ref_cache:
                self._ref_cache[key] = heat_ends(c)
            out.append(self._ref_cache[key])
        return out

    def expected_groups(self) -> int | None:
        """Heating groups of the recognised dishwasher program, if known."""
        return expected_groups(self.heat_ends(self.match.program if self.match else None))

    def _washing_match(
        self, match: MatchResult, cycle: CycleRecord, ts: float, phases: list[Phase]
    ) -> MatchResult:
        """Once heating is over, the remaining time comes from the references'
        time from heating to end (engine/phases.py); before, from the alignment."""
        assert match.program is not None
        elapsed = cycle.duration(ts)
        times = self._ref_times("heating", match.program, heating_to_end)
        remaining = remaining_after_heating(phases, elapsed, times)
        if remaining is None:
            return match
        return replace(match, remaining_s=remaining, expected_duration_s=elapsed + remaining)

    def _phases_of(self, cycle: CycleRecord, ts: float) -> list[Phase]:
        """Phases of the running cycle, recomputed once per new window; sets `phase`."""
        elapsed = cycle.duration(ts)
        key = (cycle.id, int(elapsed // WINDOW_S))
        if key != self._phase_key:
            self._phase_key = key
            if self.config.dishwasher:
                self._phases = dish_label(windows(cycle.trace, elapsed), self.expected_groups())
            elif self.config.sensor_drying:
                segs = cycle_segments(cycle, True, ts)
                self._phases = [s.phase for s in segs]
            else:
                self._phases = label(windows(cycle.trace, elapsed))
        self.phase = self._phases[-1] if self._phases else None
        return self._phases

    def _cooling_times(self, program: str) -> list[float]:
        return self._ref_times("cooling", program, cooling_time)

    def _ref_times(
        self, kind: str, program: str, measure: Callable[[CycleRecord], float | None]
    ) -> list[float]:
        """A per-reference time (cooling, heating to end), measured once per cycle."""
        times = []
        for c in self.timing_references().get(program, []):
            key = (kind, c.id)
            if key not in self._ref_cache:
                self._ref_cache[key] = measure(c)
            if (t := self._ref_cache[key]) is not None:
                times.append(t)
        return times

    def _matcher_for(self, cycle: CycleRecord) -> ProgramMatcher:
        if self._matcher is None or self._matcher_cycle != cycle.id:
            self._matcher = ProgramMatcher(self.references())
            self._matcher_cycle = cycle.id
            self._checkpoint = None
        return self._matcher

    def _on_finished(self, cycle: CycleRecord) -> None:
        # Recognition runs for labelled cycles too, so its accuracy can be measured.
        if self._matcher is not None and self._matcher_cycle == cycle.id:
            cycle.known_programs = sorted(self._matcher.programs)
            final = self._matcher.final(self._checkpoint)
            if final is not None:
                program, conf = final
                cycle.recognised = program
                cycle.match_confidence = round(conf, 3)
                if (
                    cycle.program is None
                    and conf >= self.config.auto_label_confidence
                    and not cycle.interrupted
                ):
                    cycle.program = program
                    cycle.program_source = LabelSource.AUTO
            elif cycle.known_programs:
                cycle.match_confidence = 0.0
        self.history.append(cycle)
        self._trim()
        self._invalidate()
        self.match = None

    def _invalidate(self) -> None:
        self._matcher = None
        self._matcher_cycle = None
        self._checkpoint = None

    def _trim(self) -> None:
        keep = {c.id for c in self.history[-KEEP_RECENT:]}
        for program in self.programs:
            labelled = [c for c in self.history if c.program == program]
            keep.update(c.id for c in labelled[-KEEP_LABELLED_PER_PROGRAM:])
        self.history = [c for c in self.history if c.id in keep]

    # -- programs --------------------------------------------------------

    def references(self) -> dict[str, list[CycleRecord]]:
        return select_references(self.history, self.programs)

    def timing_references(self) -> dict[str, list[CycleRecord]]:
        """References for times measured on runs (heating to end, cooling): more of them."""
        return select_references(self.history, self.programs, limit=TIMING_REFS_PER_PROGRAM)

    def find_cycle(self, target: str) -> CycleRecord | None:
        if target == CURRENT:
            return self.detector.cycle
        if target == LAST:
            return self.last_cycle
        return next((c for c in self.history if c.id == target), None)

    def label(self, target: str, program: str | None) -> CycleRecord:
        """Label a cycle by hand; `None` removes the label.

        `target` is "current", "last" or a cycle id. Unknown programs are created.
        """
        cycle = self.find_cycle(target)
        if cycle is None:
            raise KeyError(target)
        if program is not None:
            self.create_program(program)
        cycle.program = program
        cycle.program_source = LabelSource.MANUAL if program else None
        if cycle is not self.detector.cycle:
            self._invalidate()
        return cycle

    def label_from_appliance(self, cycle: CycleRecord, raw: str | None) -> bool:
        """Label a cycle with the program the appliance reports; a label by hand wins.

        Returns whether the label changed.
        """
        if not valid_program(raw) or cycle.program_source == LabelSource.MANUAL:
            return False
        assert raw is not None
        key = raw.strip()
        name = self.program_aliases.setdefault(key, program_name(key))
        if cycle.program == name and cycle.program_source == LabelSource.APPLIANCE:
            return False
        self.create_program(name)
        cycle.program = name
        cycle.program_source = LabelSource.APPLIANCE
        if cycle is not self.detector.cycle:
            self._invalidate()
        return True

    def split(self, cycle_id: str, at_s: float) -> tuple[CycleRecord, CycleRecord]:
        """Split a stored cycle at `at_s` seconds after its start; both parts are unlabelled.

        The gap between the parts no longer counts as a pause, so the learned
        end delay forgets it.
        """
        cycle = next((c for c in self.history if c.id == cycle_id), None)
        if cycle is None:
            raise KeyError(cycle_id)
        first, second = split_cycle(cycle, at_s, self.config)
        i = self.history.index(cycle)
        self.history[i : i + 1] = [first, second]
        detector = self.detector
        if not cycle.interrupted:
            parts = [p.longest_pause for p in (first, second) if not p.interrupted]
            detector.learned.replace(cycle.longest_pause, parts)
        if detector.last_cycle is not None and detector.last_cycle.id == cycle.id:
            detector.last_cycle = second
        detector.cycle_count += 1
        self._invalidate()
        return first, second

    def trim_turns(self) -> int:
        """End stored cycles where trailing anti-crease drum turns began.

        For cycles recorded before the detector recognised those turns; it
        does nothing to a cycle that does not end in them, so it can run on
        every start.
        """
        if not self.config.anti_crease:
            return 0
        trimmed = sum(cut_turns(c, self.config, c.duration()) for c in self.history)
        if trimmed:
            self._invalidate()
        return trimmed

    def import_cycles(self, cycles: list[CycleRecord]) -> int:
        """Add cycles found in the stored power history (engine/importer.py).

        A cycle that overlaps a stored one or the running one is skipped, so
        importing twice adds nothing. Counted and learned from like live ones.
        """
        taken = [(c.start, c.end if c.end is not None else c.start) for c in self.history]
        if self.detector.cycle is not None:
            taken.append((self.detector.cycle.start, float("inf")))
        added = 0
        for cycle in cycles:
            assert cycle.end is not None
            if any(cycle.start < end and start < cycle.end for start, end in taken):
                continue
            self.history.append(cycle)
            taken.append((cycle.start, cycle.end))
            self.detector.cycle_count += 1
            # Not through learn(): that one can be taken back for the last live cycle.
            if not cycle.interrupted:
                pauses = self.detector.learned.longest_pauses
                pauses.extend([cycle.longest_pause] * (2 if cycle.resumed else 1))
            added += 1
        if added:
            self.history.sort(key=lambda c: c.start)
            self._trim()
            self._invalidate()
        return added

    def create_program(self, name: str) -> None:
        name = name.strip()
        if not name:
            raise ValueError("empty program name")
        if name not in self.programs:
            self.programs.append(name)

    def rename_program(self, old: str, new: str, merge: bool = False) -> None:
        """Rename a program; with `merge`, a name that exists merges both into it.

        Merging suits programs recognition cannot tell apart (e.g. 30 and 40
        degrees of the same program): their runs become references of one.
        """
        new = new.strip()
        if old not in self.programs:
            raise KeyError(old)
        if not new:
            raise ValueError("empty program name")
        if new in self.programs and new != old:
            if not merge:
                raise ValueError(f"program {new!r} exists")
            self.programs.remove(old)
        else:
            self.programs[self.programs.index(old)] = new
        # Runs the appliance reports under the old name keep coming under the new one.
        self.program_aliases = {k: new if v == old else v for k, v in self.program_aliases.items()}
        for c in self._all_cycles():
            if c.program == old:
                c.program = new
            if c.recognised == old:
                c.recognised = new
            c.known_programs = list(dict.fromkeys(new if p == old else p for p in c.known_programs))
        self._invalidate()

    def delete_program(self, name: str) -> None:
        if name not in self.programs:
            raise KeyError(name)
        self.programs.remove(name)
        self.program_aliases = {k: v for k, v in self.program_aliases.items() if v != name}
        for c in self._all_cycles():
            if c.program == name:
                c.program = None
                c.program_source = None
            if c.recognised == name:
                c.recognised = None
            if name in c.known_programs:
                c.known_programs.remove(name)
        self._invalidate()

    # -- accuracy --------------------------------------------------------

    def accuracy(self) -> Accuracy:
        """How often recognition named the program the cycle ended up with.

        Only finished, complete, labelled cycles whose program already had
        references count. A hit is a confident recognition (the threshold of
        the automatic label) of exactly that program, so every correction of
        an automatic label, and every manual label recognition missed, is a miss.
        Misses that named the right program below that threshold are counted
        as unsure as well.
        """
        total = ProgramAccuracy()
        per_program: dict[str, ProgramAccuracy] = {}
        for c in self.history:
            if c.interrupted or not c.program or c.program not in c.known_programs:
                continue
            right = c.recognised == c.program
            sure = (c.match_confidence or 0.0) >= self.config.auto_label_confidence
            for stats in (total, per_program.setdefault(c.program, ProgramAccuracy())):
                stats.cycles += 1
                stats.hits += right and sure
                stats.unsure += right and not sure
        return Accuracy(total, per_program)

    def _all_cycles(self) -> list[CycleRecord]:
        return [*self.history, *([self.detector.cycle] if self.detector.cycle else [])]

    # -- persistence -----------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "detector": self.detector.to_dict(),
            "programs": list(self.programs),
            "program_aliases": dict(self.program_aliases),
            "cycles": [c.to_dict() for c in self.history],
        }

    @classmethod
    def from_dict(cls, config: DetectorConfig, data: dict[str, Any]) -> Tracker:
        tracker = cls(
            config,
            detector=CycleDetector.from_dict(config, data.get("detector", {})),
            programs=data.get("programs", []),
            history=[CycleRecord.from_dict(c) for c in data.get("cycles", [])],
        )
        tracker.program_aliases = dict(data.get("program_aliases", {}))
        return tracker
