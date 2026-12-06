"""Importing past runs from the recorder's history through the options flow."""

from __future__ import annotations

from datetime import timedelta

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.recorder import Recorder
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import async_wait_recording_done

from custom_components.washrdata.const import CONF_DEVICE_TYPE, CONF_POWER_SENSOR, DOMAIN
from tests.engine.test_dishwasher import CYCLES, FINISHED

from .conftest import POWER

W = {"unit_of_measurement": "W"}
PROGRAM = "select.dishwasher_active_program"
ECO_KEY = "dishcare_dishwasher_program_eco_50"
QUICK_KEY = "dishcare_dishwasher_program_quick_65"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock: Recorder, enable_custom_integrations: None) -> None:
    """The recorder must start before Home Assistant (replaces the conftest fixture)."""


async def _record_runs(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Two real dishwasher runs written as power states, before the device exists,
    with the program the appliance reported a few seconds after each start."""
    hass.states.async_set(POWER, "1.0", W)
    hass.states.async_set(PROGRAM, "unknown")
    for cycle, key in zip(CYCLES[:2], (ECO_KEY, QUICK_KEY), strict=True):
        freezer.tick(timedelta(hours=2))
        last = 0.0
        for t, w in [*cycle.trace, (cycle.duration(), 1.0)]:
            freezer.tick(timedelta(seconds=t - last))
            last = t
            hass.states.async_set(POWER, str(w), W)
            if t == cycle.trace[1][0]:
                hass.states.async_set(PROGRAM, key)
            await hass.async_block_till_done()
        hass.states.async_set(PROGRAM, "unknown")
    freezer.tick(timedelta(hours=1))
    await async_wait_recording_done(hass)


async def _import(hass: HomeAssistant, entry: MockConfigEntry, days: int) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "import_history"}
    )
    assert result["type"] is FlowResultType.FORM
    return await hass.config_entries.options.async_configure(result["flow_id"], {"days": days})


async def test_import_runs_from_history(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await _record_runs(hass, freezer)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Dishwasher",
        unique_id=POWER,
        data={"name": "Dishwasher", CONF_DEVICE_TYPE: "dishwasher", CONF_POWER_SENSOR: POWER},
        options={"program_entity": PROGRAM},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.tracker.history == []

    result = await _import(hass, entry, 10)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "imported"
    assert result["description_placeholders"] == {"count": "2", "labelled": "0"}
    history = entry.runtime_data.tracker.history
    assert len(history) == 2
    for cycle, finished in zip(history, FINISHED, strict=False):
        assert abs(cycle.duration() - finished) < 60
    # Named with the program the appliance reported (the second run is shown as Quick here).
    assert [(c.program, c.program_source) for c in history] == [
        ("Eco 50", "appliance"),
        ("Quick 65", "appliance"),
    ]
    await hass.async_block_till_done()
    assert hass.states.get("sensor.dishwasher_cycle_count").state == "2"

    # Again: nothing new.
    result = await _import(hass, entry, 10)
    assert result["description_placeholders"] == {"count": "0", "labelled": "0"}


async def test_reimport_names_stored_runs(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Imported before the program entity was set: importing again names the stored runs."""
    await _record_runs(hass, freezer)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Dishwasher",
        unique_id=POWER,
        data={"name": "Dishwasher", CONF_DEVICE_TYPE: "dishwasher", CONF_POWER_SENSOR: POWER},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await _import(hass, entry, 10)
    assert result["description_placeholders"] == {"count": "2", "labelled": "0"}
    assert [c.program for c in entry.runtime_data.tracker.history] == [None, None]

    # As the settings step does: new options, then a reload.
    hass.config_entries.async_update_entry(entry, options={"program_entity": PROGRAM})
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    result = await _import(hass, entry, 10)
    assert result["description_placeholders"] == {"count": "0", "labelled": "2"}
    tracker = entry.runtime_data.tracker
    assert [(c.program, c.program_source) for c in tracker.history] == [
        ("Eco 50", "appliance"),
        ("Quick 65", "appliance"),
    ]
    assert tracker.programs == ["Eco 50", "Quick 65"]
