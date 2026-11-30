# SPDX-License-Identifier: GPL-3.0-or-later
"""Sun position and daylight estimate for Adaptive Brightness (pure, testable).

No Home Assistant import: the integration feeds it the sun position read from
the native ``sun.sun`` entity, or computed with ``astral`` (the library Home
Assistant's Sun integration uses) from the coordinates configured in Home
Assistant (see ``sun_provider.py``).

**What the daylight estimate is — and is not.** The sun's elevation tells how
much daylight *could* reach a room, not how bright the room actually is
(clouds, curtains, trees, neighbouring buildings and window sizes are
unknown). The estimate is therefore a dimensionless 0 → 1 weight used to
*lower artificial light progressively when daylight is likely*, never a lux
value. A future ambient light sensor (lux) can provide the same weight through
:class:`DaylightEstimate` with ``source="lux"``.

Elevation landmarks (degrees):

* below −12° (nautical twilight): night, no daylight;
* −6° (civil dusk / dawn): daylight starts to count;
* 0° (sunrise / sunset, −0.833° with refraction);
* ``full_elevation`` (30° by default): full daylight. Winter noon sun stays
  low at high latitudes (≈ 19° in Paris in December), so winter days keep more
  artificial light than summer days — the seasonal behaviour comes from the
  sun itself, not from dates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
import math
from typing import Final

from astral import Observer
import astral.sun as astral_sun

TWILIGHT_ELEVATION: Final = -6.0  # civil twilight: daylight starts to count
NIGHT_ELEVATION: Final = -12.0  # nautical twilight: night
HORIZON_ELEVATION: Final = -0.833  # sunrise / sunset (with refraction)
DEFAULT_FULL_ELEVATION: Final = 30.0

SOURCE_SUN_ENTITY: Final = "sun_entity"  # Home Assistant's Sun integration
SOURCE_COMPUTED: Final = "computed"  # astral, Home Assistant's coordinates

PHASE_NIGHT: Final = "night"
PHASE_TWILIGHT: Final = "twilight"
PHASE_LOW_SUN: Final = "low_sun"
PHASE_DAY: Final = "day"

# Room exposure (only used when the windows' orientation is known).
EXPOSURE_SHADED: Final = "shaded"
EXPOSURE_NORMAL: Final = "normal"
EXPOSURE_SUNNY: Final = "sunny"
EXPOSURES: Final = (EXPOSURE_SHADED, EXPOSURE_NORMAL, EXPOSURE_SUNNY)
_EXPOSURE_GAIN: Final = {EXPOSURE_SHADED: 0.3, EXPOSURE_NORMAL: 0.6, EXPOSURE_SUNNY: 1.0}
# Share of daylight a room gets from diffuse sky light when the sun is on the
# other side of the house (rough, documented as such).
DIFFUSE_SHARE: Final = 0.6

ORIENTATIONS: Final = {
    "n": 0.0,
    "ne": 45.0,
    "e": 90.0,
    "se": 135.0,
    "s": 180.0,
    "sw": 225.0,
    "w": 270.0,
    "nw": 315.0,
}


@dataclass(frozen=True, slots=True)
class SunPosition:
    """Where the sun is (degrees) and where the value comes from."""

    elevation: float
    azimuth: float
    source: str
    rising: bool | None = None

    @property
    def phase(self) -> str:
        """night / twilight / low_sun / day (by elevation, no binary sunrise/sunset)."""
        if self.elevation < NIGHT_ELEVATION:
            return PHASE_NIGHT
        if self.elevation < HORIZON_ELEVATION:
            return PHASE_TWILIGHT
        if self.elevation < DEFAULT_FULL_ELEVATION:
            return PHASE_LOW_SUN
        return PHASE_DAY


@dataclass(frozen=True, slots=True)
class SunEvents:
    """Astronomical events of one local day (None when they do not happen)."""

    dawn: datetime | None
    sunrise: datetime | None
    noon: datetime | None
    sunset: datetime | None
    dusk: datetime | None

    def as_dict(self) -> dict[str, str | None]:
        """ISO strings (attributes / diagnostics)."""
        return {
            name: value.isoformat() if value else None
            for name, value in (
                ("dawn", self.dawn),
                ("sunrise", self.sunrise),
                ("noon", self.noon),
                ("sunset", self.sunset),
                ("dusk", self.dusk),
            )
        }


def observer(latitude: float, longitude: float, elevation: float = 0.0) -> Observer:
    """An astral observer (Home Assistant's coordinates)."""
    return Observer(latitude=latitude, longitude=longitude, elevation=elevation)


def compute_position(where: Observer, when: datetime) -> SunPosition:
    """Sun position at an aware datetime (DST-proof: computed in UTC)."""
    elevation = float(astral_sun.elevation(where, when))
    later = float(astral_sun.elevation(where, when + timedelta(minutes=10)))
    return SunPosition(
        elevation=round(elevation, 2),
        azimuth=round(float(astral_sun.azimuth(where, when)), 2),
        source=SOURCE_COMPUTED,
        rising=later > elevation,
    )


def compute_events(where: Observer, day: date, tz: tzinfo) -> SunEvents:
    """Dawn, sunrise, noon, sunset, dusk of a local day.

    Polar day or night: the events that do not happen are None — the engine
    only relies on the elevation, so it keeps working.
    """

    def _event(function, **kwargs) -> datetime | None:
        try:
            return function(where, date=day, tzinfo=tz, **kwargs)
        except ValueError:
            return None

    return SunEvents(
        dawn=_event(astral_sun.dawn),
        sunrise=_event(astral_sun.sunrise),
        noon=_event(astral_sun.noon),
        sunset=_event(astral_sun.sunset),
        dusk=_event(astral_sun.dusk),
    )


def smoothstep(value: float) -> float:
    """0 → 1, with a soft start and end (no visible steps)."""
    value = min(1.0, max(0.0, value))
    return value * value * (3 - 2 * value)


def elevation_daylight(elevation: float, full_elevation: float = DEFAULT_FULL_ELEVATION) -> float:
    """Potential daylight (0 → 1) from the elevation alone, progressive from −6°."""
    full = max(full_elevation, TWILIGHT_ELEVATION + 1)
    return smoothstep((elevation - TWILIGHT_ELEVATION) / (full - TWILIGHT_ELEVATION))


@dataclass(frozen=True, slots=True)
class RoomExposure:
    """Optional description of a room's windows (all optional)."""

    windows: bool = True
    orientation: float | None = None  # azimuth the windows face (0 = north, 180 = south)
    exposure: str = EXPOSURE_NORMAL
    sensitivity: float = 1.0  # 0 → 1: how much daylight changes the room's needs

    @classmethod
    def from_config(
        cls,
        windows: bool | None,
        orientation: str | float | None,
        exposure: str | None,
        sensitivity: float | None,
    ) -> RoomExposure:
        """From stored settings (orientation as a compass point or degrees)."""
        azimuth: float | None
        if orientation in (None, "", "unknown"):
            azimuth = None
        elif isinstance(orientation, str):
            azimuth = ORIENTATIONS.get(orientation.lower())
        else:
            azimuth = float(orientation) % 360
        return cls(
            windows=True if windows is None else bool(windows),
            orientation=azimuth,
            exposure=exposure if exposure in EXPOSURES else EXPOSURE_NORMAL,
            sensitivity=1.0 if sensitivity is None else min(1.0, max(0.0, float(sensitivity))),
        )


@dataclass(slots=True)
class DaylightEstimate:
    """Daylight weight used by the engine, with how it was obtained."""

    value: float  # 0 → 1
    source: str  # "sun" (later: "lux")
    elevation_part: float = 0.0
    orientation_factor: float = 1.0
    sensitivity: float = 1.0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """Attributes / diagnostics."""
        return {
            "value": round(self.value, 3),
            "source": self.source,
            "elevation_part": round(self.elevation_part, 3),
            "orientation_factor": round(self.orientation_factor, 3),
            "sensitivity": self.sensitivity,
            "notes": self.notes,
        }


NOTE_NO_WINDOWS: Final = "no windows: daylight ignored"
NOTE_ESTIMATE: Final = "estimate from the sun position, not a measurement"
NOTE_FACING: Final = "windows facing the sun"
NOTE_AWAY: Final = "sun on the other side of the windows"


def estimate_daylight(
    sun: SunPosition,
    room: RoomExposure | None = None,
    full_elevation: float = DEFAULT_FULL_ELEVATION,
) -> DaylightEstimate:
    """Daylight weight of a room for a sun position.

    ``elevation_daylight × sensitivity × orientation factor``. The orientation
    factor (only when the windows' orientation is known) is between
    ``DIFFUSE_SHARE`` (sun behind the house: diffuse sky light only) and 1
    (sun in front of the windows, scaled by the exposure). Without orientation
    the room is assumed to receive its full share.
    """
    room = room or RoomExposure()
    part = elevation_daylight(sun.elevation, full_elevation)
    estimate = DaylightEstimate(
        value=0.0, source="sun", elevation_part=part, sensitivity=room.sensitivity
    )
    if not room.windows:
        estimate.notes.append(NOTE_NO_WINDOWS)
        return estimate
    estimate.notes.append(NOTE_ESTIMATE)
    factor = 1.0
    if room.orientation is not None:
        facing = 0.0
        if sun.elevation > 0:
            facing = max(0.0, math.cos(math.radians(sun.azimuth - room.orientation)))
        gain = _EXPOSURE_GAIN[room.exposure]
        factor = DIFFUSE_SHARE + (1 - DIFFUSE_SHARE) * min(1.0, facing * gain / 0.6)
        estimate.notes.append(NOTE_FACING if facing > 0.5 else NOTE_AWAY)
    estimate.orientation_factor = factor
    estimate.value = min(1.0, part * room.sensitivity * factor)
    return estimate
