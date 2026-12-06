"""A real dishwasher run end to end: phase sensor through the run, the end at switch-off."""

from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.washrdata.const import CONF_DEVICE_TYPE, CONF_POWER_SENSOR, DOMAIN
from tests.engine.test_dishwasher import ECO, FINISHED

from .conftest import POWER

W = {"unit_of_measurement": "W"}
STEP_S = 30


async def test_dishwasher_run(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Dishwasher",
        unique_id=POWER,
        data={"name": "Dishwasher", CONF_DEVICE_TYPE: "dishwasher", CONF_POWER_SENSOR: POWER},
    )
    entry.add_to_hass(hass)
    hass.states.async_set(POWER, "1.0", W)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    cycle = ECO[0]
    trace = [*cycle.trace, (cycle.duration(), 1.0)]
    phases: list[str] = []
    k = 0
    for t in range(0, int(cycle.duration()) + 10 * 60, STEP_S):
        while k < len(trace) and trace[k][0] <= t:
            hass.states.async_set(POWER, str(trace[k][1]), W)
            k += 1
        freezer.tick(timedelta(seconds=STEP_S))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        phase = hass.states.get("sensor.dishwasher_phase").state
        if phase not in ("unknown", "unavailable") and (not phases or phases[-1] != phase):
            phases.append(phase)

    assert phases == ["prewash", "heating", "cleaning", "final_rinse", "drying"]
    assert hass.states.get("sensor.dishwasher_state").state == "finished"
    duration = float(hass.states.get("sensor.dishwasher_last_cycle_duration").state)
    assert abs(duration - FINISHED[0] / 60) < 1.5


PROGRAM = "select.dishwasher_active_program"
ECO_KEY = "dishcare_dishwasher_program_eco_50"


async def test_program_from_the_appliance(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """The appliance's active program names the run; it is gone again at the end."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Dishwasher",
        unique_id=POWER,
        data={"name": "Dishwasher", CONF_DEVICE_TYPE: "dishwasher", CONF_POWER_SENSOR: POWER},
        options={"program_entity": PROGRAM},
    )
    entry.add_to_hass(hass)
    hass.states.async_set(POWER, "1.0", W)
    hass.states.async_set(PROGRAM, "unknown")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    cycle = ECO[0]
    trace = [*cycle.trace, (cycle.duration(), 1.0)]
    k = 0
    for t in range(0, int(cycle.duration()) + 10 * 60, STEP_S):
        while k < len(trace) and trace[k][0] <= t:
            hass.states.async_set(POWER, str(trace[k][1]), W)
            k += 1
        if t == 60:
            hass.states.async_set(PROGRAM, ECO_KEY)
        if t == int(cycle.duration()) + 30:
            hass.states.async_set(PROGRAM, "unknown")
        freezer.tick(timedelta(seconds=STEP_S))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        if t == 30 * 60:
            # Named while it runs: recognition is forced to it.
            running = entry.runtime_data.tracker.cycle
            assert running is not None and running.program == "Eco 50"

    tracker = entry.runtime_data.tracker
    assert tracker.programs == ["Eco 50"]
    last = tracker.history[-1]
    assert (last.program, last.program_source) == ("Eco 50", "appliance")
