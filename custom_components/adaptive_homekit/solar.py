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
value.

**Light sensors.** A lux sensor gives the same weight from a measurement
(:func:`daylight_from_lux`, ``source="lux"``): on a logarithmic scale (the eye
and daylight both span decades), from ``LUX_DARK`` (no daylight) to the
sensor's *full daylight* level. An **outdoor** sensor replaces the sun's
elevation and the room's windows, orientation and exposure still apply; an
**indoor** sensor already measures the room, so only its sensitivity applies.
With the sun's position known, the two are fused (:func:`daylight_from_lux`):
nothing counts as daylight after dusk, an outdoor sensor reading darkness under
a high sun is not believed (:func:`lux_implausible`), and a kept indoor reading
follows the sun since it was taken (:func:`follow_sun`).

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

SOURCE_SUN: Final = "sun"  # daylight estimated from the sun's elevation
SOURCE_LUX: Final = "lux"  # daylight measured by a light sensor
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
    source: str  # SOURCE_SUN or SOURCE_LUX
    elevation_part: float = 0.0
    orientation_factor: float = 1.0
    sensitivity: float = 1.0
    notes: list[str] = field(default_factory=list)
    lux: float | None = None  # measured value used (lux source only)
    lux_part: float = 0.0
    sensor: str | None = None
    placement: str | None = None
    held: bool = False  # indoor: last reading taken with the lights off

    def as_dict(self) -> dict[str, object]:
        """Attributes / diagnostics."""
        data: dict[str, object] = {
            "value": round(self.value, 3),
            "source": self.source,
            "elevation_part": round(self.elevation_part, 3),
            "orientation_factor": round(self.orientation_factor, 3),
            "sensitivity": self.sensitivity,
            "notes": self.notes,
        }
        if self.source == SOURCE_LUX:
            data.update(
                lux=self.lux,
                lux_part=round(self.lux_part, 3),
                sensor=self.sensor,
                placement=self.placement,
                held=self.held,
            )
        return data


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
        value=0.0, source=SOURCE_SUN, elevation_part=part, sensitivity=room.sensitivity
    )
    if not room.windows:
        estimate.notes.append(NOTE_NO_WINDOWS)
        return estimate
    estimate.notes.append(NOTE_ESTIMATE)
    factor = _orientation_factor(sun, room, estimate.notes)
    estimate.orientation_factor = factor
    estimate.value = min(1.0, part * room.sensitivity * factor)
    return estimate


def _orientation_factor(sun: SunPosition | None, room: RoomExposure, notes: list[str]) -> float:
    """Share of daylight the windows get from where the sun is (1 if unknown)."""
    if room.orientation is None or sun is None:
        return 1.0
    facing = 0.0
    if sun.elevation > 0:
        facing = max(0.0, math.cos(math.radians(sun.azimuth - room.orientation)))
    gain = _EXPOSURE_GAIN[room.exposure]
    notes.append(NOTE_FACING if facing > 0.5 else NOTE_AWAY)
    return DIFFUSE_SHARE + (1 - DIFFUSE_SHARE) * min(1.0, facing * gain / 0.6)


# ------------------------------------------------------------- light sensors

LUX_OUTDOOR: Final = "outdoor"
LUX_INDOOR: Final = "indoor"
LUX_PLACEMENTS: Final = (LUX_OUTDOOR, LUX_INDOOR)
LUX_DARK: Final = 10.0  # below: no daylight (deep dusk outdoors, dark room indoors)
# Level read as full daylight when not set: an overcast day outdoors, a bright
# room by day indoors.
DEFAULT_LUX_FULL: Final = {LUX_OUTDOOR: 10_000.0, LUX_INDOOR: 300.0}

NOTE_LUX_OUTDOOR: Final = "measured outdoors"
NOTE_LUX_INDOOR: Final = "measured in the room"
NOTE_LUX_HELD: Final = "indoor reading taken with the lights off"
NOTE_LUX_FOLLOWS_SUN: Final = "kept reading follows the sun since it was taken"
NOTE_LUX_NIGHT: Final = "sun below the horizon: the light measured is not daylight"
NOTE_LUX_DARK_IN_DAY: Final = (
    "outdoor light sensor reads darkness with the sun up (covered or faulty?): sun estimate used"
)
# A sensor outdoors reading at most LUX_DARK with the sun this high is not credible.
PLAUSIBILITY_ELEVATION: Final = 10.0
# Below this sun part, a kept reading follows the sun by difference, not by ratio.
FOLLOW_MIN_PART: Final = 0.1


@dataclass(frozen=True, slots=True)
class LuxReading:
    """A light sensor value ready for the engine (validated by the integration)."""

    lux: float
    sensor: str
    placement: str = LUX_OUTDOOR
    full: float | None = None  # full daylight level (lux); None: placement default
    held: bool = False
    # Kept indoor reading: the sun's part (elevation_daylight) when it was taken.
    sun_part_then: float | None = None

    @property
    def full_daylight(self) -> float:
        """Level read as full daylight."""
        full = self.full or DEFAULT_LUX_FULL.get(self.placement, DEFAULT_LUX_FULL[LUX_OUTDOOR])
        return max(full, LUX_DARK * 2)


def lux_daylight(lux: float, full: float) -> float:
    """Daylight (0 → 1) from a light level, on a logarithmic scale from ``LUX_DARK``."""
    if lux <= LUX_DARK:
        return 0.0
    full = max(full, LUX_DARK * 2)
    return smoothstep(math.log10(lux / LUX_DARK) / math.log10(full / LUX_DARK))


def lux_implausible(reading: LuxReading, sun: SunPosition | None) -> str | None:
    """Why an outdoor reading cannot be daylight (None: credible).

    An outdoor sensor reading darkness with the sun well above the horizon is
    covered, misplaced or faulty: even a storm at noon leaves hundreds of lux.
    """
    if (
        sun is not None
        and reading.placement != LUX_INDOOR
        and sun.elevation >= PLAUSIBILITY_ELEVATION
        and reading.lux <= LUX_DARK
    ):
        return NOTE_LUX_DARK_IN_DAY
    return None


def follow_sun(part: float, sun_then: float, sun_now: float) -> float:
    """A kept measurement moved with the sun since it was taken.

    The room keeps its ratio to the sun's potential (a room measured at half
    the sun's potential stays at half as the sun sets); near night, where a
    ratio means nothing, it keeps its difference instead.
    """
    if sun_then >= FOLLOW_MIN_PART:
        return min(1.0, max(0.0, part * sun_now / sun_then))
    return min(1.0, max(0.0, part + sun_now - sun_then))


def daylight_from_lux(
    reading: LuxReading,
    room: RoomExposure | None = None,
    sun: SunPosition | None = None,
    full_elevation: float = DEFAULT_FULL_ELEVATION,
) -> DaylightEstimate:
    """Daylight weight of a room from a light sensor, checked against the sun.

    Outdoors: ``lux part × sensitivity × orientation factor`` (no windows: no
    daylight), like the sun estimate with the measurement instead of the
    elevation. Indoors the sensor already measures the room: ``lux part ×
    sensitivity``.

    With the sun's position known, the measurement is fused with it: a kept
    indoor reading follows the sun since it was taken (:func:`follow_sun`), and
    nothing counts as daylight once the sun is below civil twilight (porch
    lights, a neighbour's lamp).
    """
    room = room or RoomExposure()
    part = lux_daylight(reading.lux, reading.full_daylight)
    notes: list[str] = []
    if sun is not None:
        sun_now = elevation_daylight(sun.elevation, full_elevation)
        if reading.held and reading.sun_part_then is not None:
            part = follow_sun(part, reading.sun_part_then, sun_now)
            notes.append(NOTE_LUX_FOLLOWS_SUN)
        if sun_now == 0 and part > 0:
            part = 0.0
            notes.append(NOTE_LUX_NIGHT)
    estimate = DaylightEstimate(
        value=0.0,
        source=SOURCE_LUX,
        sensitivity=room.sensitivity,
        lux=round(reading.lux, 1),
        lux_part=part,
        sensor=reading.sensor,
        placement=reading.placement,
        held=reading.held,
    )
    if reading.placement == LUX_INDOOR:
        estimate.notes.append(NOTE_LUX_INDOOR)
        if reading.held:
            estimate.notes.append(NOTE_LUX_HELD)
        estimate.notes.extend(notes)
        estimate.value = min(1.0, part * room.sensitivity)
        return estimate
    if not room.windows:
        estimate.notes.append(NOTE_NO_WINDOWS)
        return estimate
    estimate.notes.append(NOTE_LUX_OUTDOOR)
    estimate.notes.extend(notes)
    factor = _orientation_factor(sun, room, estimate.notes)
    estimate.orientation_factor = factor
    estimate.value = min(1.0, part * room.sensitivity * factor)
    return estimate
