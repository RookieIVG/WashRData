"""Import past cycles from the recorder's history of the power sensor."""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .device import parse_power
from .engine.importer import program_during, replay_history

if TYPE_CHECKING:
    from .device import WashRDataDevice


def recorder_available(hass: HomeAssistant) -> bool:
    return "recorder" in hass.config.components


async def async_import_history(hass: HomeAssistant, device: WashRDataDevice, days: float) -> tuple[int, int]:
    """Replay the last `days` of the power sensor's history.

    Returns the number of cycles added and of stored cycles newly named with
    the program the appliance reported.
    """
    # Imported here: the recorder is optional (after_dependencies).
    from homeassistant.components.recorder import get_instance, history

    end = dt_util.utcnow()
    start = end - timedelta(days=days)
    entity = device.power_entity
    states = await get_instance(hass).async_add_executor_job(
        partial(
            history.state_changes_during_period,
            hass,
            start,
            end,
            entity,
            no_attributes=False,
            include_start_time_state=True,
        )
    )
    samples = [(s.last_updated_timestamp, parse_power(s)) for s in states.get(entity, [])]
    programs: list[tuple[float, str]] = []
    if device.program_entity:
        program_states = await get_instance(hass).async_add_executor_job(
            partial(
                history.state_changes_during_period,
                hass,
                start,
                end,
                device.program_entity,
                no_attributes=True,
                include_start_time_state=True,
            )
        )
        programs = [
            (s.last_updated_timestamp, s.state) for s in program_states.get(device.program_entity, [])
        ]
    tracker = device.tracker
    # A running cycle is live detection's; the replay stops where it began.
    until = tracker.detector.cycle.start if tracker.detector.cycle else end.timestamp()
    cycles = await hass.async_add_executor_job(
        replay_history, device.config, samples, until, tracker.detector.learned
    )
    for cycle in cycles:
        tracker.label_from_appliance(cycle, program_during(programs, cycle))
    added = tracker.import_cycles(cycles)
    # Runs stored before the program entity was set (live or by an earlier
    # import) get the program the appliance reported for them now.
    labelled = 0
    if programs:
        new = {id(c) for c in cycles}
        for cycle in tracker.history:
            if id(cycle) in new or cycle.end is None or cycle.start < start.timestamp():
                continue
            if tracker.label_from_appliance(cycle, program_during(programs, cycle)):
                labelled += 1
    if added or labelled:
        device.changed(save_now=True)
    return added, labelled
