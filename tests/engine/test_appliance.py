"""Programs reported by the appliance: readable names, labels, aliases, history."""

from __future__ import annotations

import pytest

from engine import PRESETS, CycleRecord, DeviceType, LabelSource, Tracker
from engine.appliance import program_name, valid_program
from engine.importer import program_during


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("dishcare_dishwasher_program_eco_50", "Eco 50"),
        ("dishcare_dishwasher_program_quick_65", "Quick 65"),
        ("dishcare_dishwasher_program_intensiv_70", "Intensiv 70"),
        ("laundry_care_washer_program_cotton", "Cotton"),
        ("Dishcare.Dishwasher.Program.Eco50", "Eco50"),
        ("Baumwolle 40", "Baumwolle 40"),
        ("eco", "Eco"),
    ],
)
def test_program_name(raw: str, name: str) -> None:
    assert program_name(raw) == name


@pytest.mark.parametrize("raw", [None, "", "unknown", "unavailable", "off"])
def test_states_without_program(raw: str | None) -> None:
    assert not valid_program(raw)


def tracker_with_run() -> tuple[Tracker, CycleRecord]:
    tracker = Tracker(PRESETS[DeviceType.DISHWASHER])
    cycle = CycleRecord(start=1000.0, end=5000.0, trace=[(0.0, 30.0)])
    tracker.history.append(cycle)
    return tracker, cycle


def test_appliance_labels_a_run_and_creates_the_program() -> None:
    tracker, cycle = tracker_with_run()
    assert tracker.label_from_appliance(cycle, "dishcare_dishwasher_program_eco_50")
    assert (cycle.program, cycle.program_source) == ("Eco 50", LabelSource.APPLIANCE)
    assert tracker.programs == ["Eco 50"]
    assert not tracker.label_from_appliance(cycle, "dishcare_dishwasher_program_eco_50")
    assert not tracker.label_from_appliance(cycle, "unknown")
    # The appliance's label counts as known, like one set by hand.
    assert tracker.references() == {"Eco 50": [cycle]}


def test_a_label_by_hand_wins() -> None:
    tracker, cycle = tracker_with_run()
    tracker.label(cycle.id, "Spar")
    assert not tracker.label_from_appliance(cycle, "dishcare_dishwasher_program_eco_50")
    assert (cycle.program, cycle.program_source) == ("Spar", LabelSource.MANUAL)


def test_renamed_program_keeps_receiving_runs() -> None:
    tracker, cycle = tracker_with_run()
    tracker.label_from_appliance(cycle, "dishcare_dishwasher_program_eco_50")
    tracker.rename_program("Eco 50", "Eco")
    other = CycleRecord(start=9000.0, end=12000.0)
    tracker.history.append(other)
    tracker.label_from_appliance(other, "dishcare_dishwasher_program_eco_50")
    assert other.program == "Eco" and tracker.programs == ["Eco"]
    restored = Tracker.from_dict(tracker.config, tracker.to_dict())
    assert restored.program_aliases == {"dishcare_dishwasher_program_eco_50": "Eco"}
    tracker.delete_program("Eco")
    assert tracker.program_aliases == {}


def test_program_from_the_entity_history() -> None:
    cycle = CycleRecord(start=1000.0, end=5000.0)
    eco, quick = "dishcare_dishwasher_program_eco_50", "dishcare_dishwasher_program_quick_65"
    # Reported a few seconds after the power rose, gone at the end (Home Connect's active program).
    assert program_during([(0.0, "unknown"), (1004.0, eco), (5000.0, "unknown")], cycle) == eco
    # Selected before the start and held.
    assert program_during([(500.0, quick)], cycle) == quick
    # Set soon after the start wins over an earlier selection.
    assert program_during([(500.0, quick), (1100.0, eco)], cycle) == eco
    # Nothing reported, or only after the run.
    assert program_during([(0.0, "unknown"), (6000.0, eco)], cycle) is None
