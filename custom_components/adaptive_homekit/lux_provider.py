# SPDX-License-Identifier: GPL-3.0-or-later
"""Light sensors (lux) for Adaptive Brightness, read from Home Assistant.

A profile (global or room) can name a light sensor. Its value replaces the
daylight estimated from the sun's elevation (see ``solar.daylight_from_lux``);
whenever it cannot be used, the engine falls back to the sun estimate and the
computation says why.

**Indoor sensors and feedback.** A sensor inside a room also measures the
lights this integration controls: more light measured → lower target → less
light measured → higher target. Its value is therefore only taken while every
exposed light using that sensor is off, and has been off for
``SETTLE_SECONDS`` (fades end, the sensor reports). While they are on, the last
such reading is used for at most ``HOLD_SECONDS``, following the sun since it
was taken (``solar.follow_sun``); after that the sun estimate is used.
Readings are taken at each Adaptive Brightness cycle and whenever a
target is computed. Lights not exposed by the bridge cannot be accounted for.

Outdoor sensors are read as they are: they do not see the lights.
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Final

from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_UNIT_OF_MEASUREMENT,
    LIGHT_LUX,
    STATE_ON,
)

from .solar import LUX_INDOOR, LuxReading, elevation_daylight

if TYPE_CHECKING:
    from .bridge import AdaptiveHomeKitBridge
    from .brightness_profiles import EffectiveProfile

SETTLE_SECONDS: Final = 60.0
# How long a reading taken with the lights off is used while they are on: it
# follows the sun when the sun's position is known, otherwise it is kept as is.
HOLD_SECONDS: Final = 4 * 3600.0
HOLD_SECONDS_WITHOUT_SUN: Final = 3600.0
ILLUMINANCE: Final = "illuminance"
LUX_UNITS: Final = (LIGHT_LUX, "lux")

NOTE_UNAVAILABLE: Final = "light sensor unavailable: sun estimate used"
NOTE_INVALID: Final = "light sensor value is not an illuminance in lx: sun estimate used"
NOTE_NOT_YET: Final = "indoor light sensor: no reading with the lights off yet: sun estimate used"
NOTE_EXPIRED: Final = (
    "indoor light sensor: last reading with the lights off is too old: sun estimate used"
)


class LuxProvider:
    """Validated light sensor readings for the engine (one per bridge)."""

    def __init__(self, bridge: AdaptiveHomeKitBridge) -> None:
        self.bridge = bridge
        self.hass = bridge.hass
        # sensor → (lux, monotonic, sun part then or None)
        self._held: dict[str, tuple[float, float, float | None]] = {}
        self._last_off: dict[str, float] = {}  # sensor → when one of its lights went off
        self._users: dict[str, list[str]] | None = None  # indoor sensor → its lights

    def invalidate(self) -> None:
        """Profiles changed: recompute which lights use which indoor sensor."""
        self._users = None

    def _indoor_users(self) -> dict[str, list[str]]:
        if self._users is None:
            users: dict[str, list[str]] = {}
            for entity_id in self.bridge.accessories:
                profile = self.bridge.brightness_profile(entity_id)
                if profile.lux_sensor and profile.lux_placement == LUX_INDOOR:
                    users.setdefault(profile.lux_sensor, []).append(entity_id)
            self._users = users
        return self._users

    def value(self, sensor: str) -> float | str:
        """The sensor's illuminance (lx), or why it cannot be used."""
        state = self.hass.states.get(sensor)
        if state is None:
            return NOTE_UNAVAILABLE
        unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
        if unit not in LUX_UNITS and state.attributes.get(ATTR_DEVICE_CLASS) != ILLUMINANCE:
            return NOTE_INVALID
        try:
            lux = float(state.state)
        except ValueError:
            return NOTE_UNAVAILABLE  # unavailable, unknown
        if not math.isfinite(lux) or lux < 0:
            return NOTE_INVALID
        return lux

    def light_off(self, entity_id: str) -> None:
        """A light went off: its indoor sensor needs time before it reads daylight."""
        for sensor, lights in self._indoor_users().items():
            if entity_id in lights:
                self._last_off[sensor] = time.monotonic()

    def _dark(self, sensor: str, now: float) -> bool:
        """Every light using this indoor sensor is off, and has settled."""
        for entity_id in self._indoor_users().get(sensor, ()):
            state = self.hass.states.get(entity_id)
            if state is not None and state.state == STATE_ON:
                return False
        return now - self._last_off.get(sensor, -math.inf) >= SETTLE_SECONDS

    def _observe(self, sensor: str, now: float) -> float | str | None:
        """Take the indoor sensor's value if the room is dark (None: lights on)."""
        if not self._dark(sensor, now):
            return None
        value = self.value(sensor)
        if not isinstance(value, str):
            self._held[sensor] = (value, now, self._sun_part())
        return value

    def _sun_part(self) -> float | None:
        """The sun's part of daylight now (what a kept reading is followed from)."""
        conditions = self.bridge.brightness_conditions()
        if conditions.sun is None:
            return None
        return elevation_daylight(conditions.sun.elevation, conditions.full_elevation)

    def observe(self) -> None:
        """Adaptive Brightness cycle: take the indoor readings that can be taken."""
        now = time.monotonic()
        for sensor in self._indoor_users():
            self._observe(sensor, now)

    def reading(self, profile: EffectiveProfile) -> LuxReading | str | None:
        """Reading for a profile (None: no sensor; a note: not usable now)."""
        sensor = profile.lux_sensor
        if not sensor:
            return None
        placement, full = profile.lux_placement, profile.lux_full
        if placement != LUX_INDOOR:
            value = self.value(sensor)
            return value if isinstance(value, str) else LuxReading(value, sensor, placement, full)
        now = time.monotonic()
        observed = self._observe(sensor, now)
        if observed is not None:
            if isinstance(observed, str):
                return observed
            return LuxReading(observed, sensor, placement, full)
        held = self._held.get(sensor)
        if held is None:
            return NOTE_NOT_YET
        lux, taken, sun_then = held
        if now - taken > (HOLD_SECONDS if sun_then is not None else HOLD_SECONDS_WITHOUT_SUN):
            return NOTE_EXPIRED
        return LuxReading(lux, sensor, placement, full, held=True, sun_part_then=sun_then)
