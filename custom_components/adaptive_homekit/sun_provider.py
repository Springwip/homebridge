# SPDX-License-Identifier: GPL-3.0-or-later
"""Sun data for Adaptive Brightness, from Home Assistant.

Priority (setting ``sun_source``):

* ``auto`` (default): the native Sun integration (``sun.sun``: elevation,
  azimuth, rising), otherwise the position computed locally with ``astral``
  from the coordinates configured in Home Assistant — the same library and
  coordinates the Sun integration uses, so no second location setting;
* ``sun_entity``: ``sun.sun`` only; when it is missing or unavailable the
  engine falls back to the hourly curves;
* ``computed``: always computed locally.

Charts and forecasts (a whole day) are always computed, since ``sun.sun``
only knows the present. Everything is local; nothing is downloaded.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from typing import Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .brightness_profiles import SUN_AUTO, SUN_COMPUTED, SUN_ENTITY, Conditions
from .solar import (
    DEFAULT_FULL_ELEVATION,
    SOURCE_SUN_ENTITY,
    SunEvents,
    SunPosition,
    compute_events,
    compute_position,
    observer,
)

_LOGGER = logging.getLogger(__name__)

SUN_ENTITY_ID: Final = "sun.sun"
# The sun moves ≈ 0.25° in a minute: current conditions are reused for 30 s.
CURRENT_CACHE_SECONDS: Final = 30


class SunProvider:
    """Sun position and events for the engine (one per bridge)."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._warned = False
        # The current conditions are shared by every light of an evaluation.
        self._current: tuple[tuple[Any, ...], Conditions] | None = None

    # ----------------------------------------------------------- positions

    def _observer(self) -> Any | None:
        config = self.hass.config
        if config.latitude is None or config.longitude is None:
            return None
        return observer(config.latitude, config.longitude, config.elevation or 0)

    def _from_entity(self) -> SunPosition | None:
        state = self.hass.states.get(SUN_ENTITY_ID)
        if state is None or state.state in ("unavailable", "unknown"):
            return None
        try:
            elevation = float(state.attributes["elevation"])
            azimuth = float(state.attributes["azimuth"])
        except KeyError, TypeError, ValueError:
            return None
        rising = state.attributes.get("rising")
        return SunPosition(
            elevation, azimuth, SOURCE_SUN_ENTITY, rising if isinstance(rising, bool) else None
        )

    def computed(self, when: datetime) -> SunPosition | None:
        """Position computed from Home Assistant's coordinates."""
        where = self._observer()
        if where is None:
            return None
        try:
            return compute_position(where, when)
        except (ValueError, OverflowError) as err:  # pragma: no cover - astral edge cases
            if not self._warned:
                _LOGGER.warning("Sun position cannot be computed: %s", err)
                self._warned = True
            return None

    def position(self, source: str, when: datetime | None = None) -> SunPosition | None:
        """Current position (``when`` None) or at a given time (always computed)."""
        if when is not None:
            return None if source == SUN_ENTITY else self.computed(when)
        if source in (SUN_AUTO, SUN_ENTITY):
            sun = self._from_entity()
            if sun is not None or source == SUN_ENTITY:
                return sun
        if source in (SUN_AUTO, SUN_COMPUTED):
            return self.computed(dt_util.utcnow())
        return None

    def conditions(
        self,
        source: str,
        full_elevation: float = DEFAULT_FULL_ELEVATION,
        when: datetime | None = None,
        forecast: bool = False,
    ) -> Conditions:
        """Conditions for the engine, now or at ``when``.

        ``forecast`` computes the position even for ``sun_entity`` (charts).
        """
        if when is None:
            sun_state = self.hass.states.get(SUN_ENTITY_ID)
            now = dt_util.utcnow()
            key = (
                source,
                full_elevation,
                int(now.timestamp() // CURRENT_CACHE_SECONDS),
                sun_state.last_updated if sun_state else None,
            )
            if self._current is not None and self._current[0] == key:
                return self._current[1]
            conditions = self._conditions(source, full_elevation, None, forecast)
            self._current = (key, conditions)
            return conditions
        return self._conditions(source, full_elevation, when, forecast)

    def _conditions(
        self, source: str, full_elevation: float, when: datetime | None, forecast: bool
    ) -> Conditions:
        moment = when or dt_util.now()
        if when is None:
            sun = self.position(source)
        else:
            sun = self.computed(when) if forecast or source != SUN_ENTITY else None
        return Conditions(
            local_time=dt_util.as_local(moment),
            sun=sun,
            full_elevation=float(full_elevation),
        )

    # -------------------------------------------------------------- events

    def events(self, day: date | None = None) -> SunEvents | None:
        """Dawn / sunrise / noon / sunset / dusk of a local day (computed)."""
        where = self._observer()
        if where is None:
            return None
        day = day or dt_util.now().date()
        return compute_events(where, day, dt_util.get_default_time_zone())

    def day_samples(
        self, step_minutes: int = 15, day: date | None = None
    ) -> list[tuple[int, datetime]]:
        """Local wall-clock minutes of a day with their aware datetimes (charts).

        Built from local midnight, so a DST day simply has a missing or a
        repeated hour, like the clock.
        """
        day = day or dt_util.now().date()
        tz = dt_util.get_default_time_zone()
        start = datetime(day.year, day.month, day.day, tzinfo=tz)
        samples = []
        for minute in range(0, 1440, step_minutes):
            local = start + timedelta(minutes=minute)
            samples.append((minute, local))
        return samples
