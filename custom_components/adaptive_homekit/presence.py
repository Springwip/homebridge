# SPDX-License-Identifier: GPL-3.0-or-later
"""Presence for Adaptive Brightness: is a room empty?

A room can name an occupancy / motion / presence sensor (``binary_sensor``).
When it has reported nobody for the room's delay, and the light has been on
for at least as long, the light's brightness is capped at the room's *vacancy
level* (see ``brightness_profiles``). Lights are never turned off.

Safe by default: a sensor that is missing, unavailable or unknown counts as
someone being there, so a failure never dims a room. The delay also counts
from the light's own turn on, so that a room someone has just entered is not
dimmed while its sensor has not reacted yet.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .brightness_profiles import Vacancy

PRESENCE_DEVICE_CLASSES: Final = ["occupancy", "motion", "presence"]


def vacancy(
    hass: HomeAssistant,
    sensor: str | None,
    light: str,
    delay_minutes: float,
    level: float,
    now: datetime | None = None,
) -> Vacancy | None:
    """The vacancy of the light's room, or None when someone may be there."""
    if not sensor:
        return None
    state = hass.states.get(sensor)
    if state is None or state.state != STATE_OFF:
        return None  # occupied, or unknown: never dim on a failure
    since = state.last_changed
    light_state = hass.states.get(light)
    if light_state is not None and light_state.last_changed > since:
        since = light_state.last_changed  # turned on after the room emptied
    now = now or dt_util.utcnow()
    if now - since < timedelta(minutes=max(0.0, delay_minutes)):
        return None
    return Vacancy(since, level)


def vacancy_ends_at(hass: HomeAssistant, sensor: str, delay_minutes: float) -> datetime | None:
    """When a sensor reporting nobody will make its rooms empty (None: it does not)."""
    state = hass.states.get(sensor)
    if state is None or state.state != STATE_OFF:
        return None
    return state.last_changed + timedelta(minutes=max(0.0, delay_minutes))
