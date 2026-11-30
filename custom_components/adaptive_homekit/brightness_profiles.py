# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive Brightness: profile resolution and target computation (pure).

This module is the single place where the target brightness of a light is
decided. It has no Home Assistant dependency.

Profiles
========

Four levels, each stored as a *partial* dictionary (a missing or ``None`` key
is inherited), so editing a parent never overwrites a child's choices::

    global → room (HA area) → function (main, ambient, reading…) → light

The settings do not all play the same role, so they are not all inherited the
same way. This is what lets a function have its own needs *without
overwriting the needs of the room*:

* **ambience** (the room's needs: evening / day / night levels, night hours,
  min / max) — light > room > global. A function never replaces them; it
  modulates them (factor, own floor / cap, solar response, night behaviour).
* **room environment** (windows, orientation, exposure, daylight sensitivity,
  light sensor) — room > global.
* **function behaviour** (factor, solar response, night behaviour) — light >
  function (user settings > built-in defaults of the function) > neutral.
* **engine behaviour** (enabled, modes, transitions, suspension, calibration,
  curve) — light > function > room > global.

Limits combine instead of replacing each other::

    low  = max(room min, function min)     high = min(room max, function max)
    if low > high: high = low              (the function's needs win)
    light min / max, when set, replace low / high.

So a reading lamp (min 60 %) stays readable in a dim bedroom (max 40 %), and a
decorative light (max 35 %) stays discreet in a bright living room.

Computation (each factor and each limit applied exactly once)
=============================================================

1. **base** level, in % —
   *solar mode* (default): ``awake = evening + (day − evening) × daylight``,
   where ``daylight = room daylight (measured by the light sensor of the room
   or of the house when one is set and readable, otherwise estimated from the
   sun's elevation; orientation and sensitivity applied) × function solar
   response``; then the night schedule blends it
   towards the night level: ``base = awake × (1 − n) + night × n``, ``n`` going
   0 → 1 progressively over ``night_ramp`` minutes before ``night_start`` and
   back after ``night_end`` (wall clock, DST-proof);
   *curve mode*, or solar data unavailable: the effective 24 h curve.
2. × the factor (light, otherwise function, otherwise 1.0);
3. limited to ``[low, high]`` (above);
4. optional lumen calibration (share of a reference flux → this light's own
   level, from documented lumens; approximation, see :func:`calibrate`);
5. limited to what the device accepts (documented minimum, 1–100 %, never 0:
   Adaptive Brightness never turns a light off).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from .brightness_curve import (
    DEFAULT_CURVE_CONFIG,
    MAX_BRIGHTNESS,
    MIN_BRIGHTNESS,
    BrightnessCurve,
    CurveError,
    parse_time,
)
from .solar import (
    DEFAULT_FULL_ELEVATION,
    LUX_INDOOR,
    LUX_OUTDOOR,
    DaylightEstimate,
    LuxReading,
    RoomExposure,
    SunPosition,
    daylight_from_lux,
    estimate_daylight,
    lux_implausible,
    smoothstep,
)

LEVEL_GLOBAL: Final = "global"
LEVEL_ROOM: Final = "room"
LEVEL_FUNCTION: Final = "function"
LEVEL_LIGHT: Final = "light"
LEVEL_BUILTIN: Final = "builtin"  # built-in default of a function

# ---------------------------------------------------------------- fields

# Engine behaviour: light > function > room > global.
F_ENABLED: Final = "enabled"
F_ON_TURN_ON: Final = "on_turn_on"
F_CONTINUOUS: Final = "continuous"
F_MODE: Final = "mode"
F_CURVE: Final = "curve"
F_TRANSITION: Final = "transition"
F_TURN_ON_TRANSITION: Final = "turn_on_transition"
F_SUSPEND_MINUTES: Final = "suspend_minutes"
F_RESUME_ON_TURN_ON: Final = "resume_on_turn_on"
F_CALIBRATION: Final = "calibration"  # use the lumens of the hardware
F_REFERENCE_LUMENS: Final = "reference_lumens"  # flux that 100 % stands for

MODE_SOLAR: Final = "solar"
MODE_CURVE: Final = "curve"
MODES: Final = (MODE_SOLAR, MODE_CURVE)

# Ambience (the room's needs): light > room > global.
F_EVENING: Final = "evening_brightness"  # sun down, before the night
F_DAY: Final = "day_brightness"  # full daylight
F_NIGHT: Final = "night_brightness"
F_NIGHT_START: Final = "night_start"
F_NIGHT_END: Final = "night_end"
F_NIGHT_RAMP: Final = "night_ramp"  # minutes
F_MIN: Final = "min_brightness"
F_MAX: Final = "max_brightness"

# Room environment: room > global.
F_WINDOWS: Final = "windows"
F_ORIENTATION: Final = "orientation"
F_EXPOSURE: Final = "exposure"
F_DAYLIGHT_SENSITIVITY: Final = "daylight_sensitivity"  # % (0–100)
# Light sensor (lux) measuring the daylight: global (the house) or per room.
F_LUX_SENSOR: Final = "lux_sensor"  # sensor entity id
F_LUX_PLACEMENT: Final = "lux_placement"  # outdoor / indoor
F_LUX_FULL: Final = "lux_full_daylight"  # lux read as full daylight

# Function behaviour: light > function > neutral.
F_FACTOR: Final = "factor"
F_SOLAR_RESPONSE: Final = "solar_response"  # % (0–100)
F_NIGHT_BEHAVIOUR: Final = "night_behaviour"
NIGHT_FOLLOW: Final = "follow"  # dim to the room's night level
NIGHT_KEEP: Final = "keep"  # keep the evening level
NIGHT_MINIMUM: Final = "minimum"  # go down to the minimum
NIGHT_BEHAVIOURS: Final = (NIGHT_FOLLOW, NIGHT_KEEP, NIGHT_MINIMUM)
DEFAULT_FACTOR: Final = 1.0

ENGINE_FIELDS: Final[dict[str, Any]] = {
    F_ENABLED: True,
    F_ON_TURN_ON: True,
    F_CONTINUOUS: True,
    F_MODE: MODE_SOLAR,
    F_CURVE: DEFAULT_CURVE_CONFIG,
    F_TRANSITION: 300,  # seconds, continuous adjustments
    F_TURN_ON_TRANSITION: 0.5,  # seconds, applied when a light turns on
    F_SUSPEND_MINUTES: 120,
    F_RESUME_ON_TURN_ON: True,
    F_CALIBRATION: False,
    F_REFERENCE_LUMENS: 800,
}
AMBIENCE_FIELDS: Final[dict[str, Any]] = {
    F_EVENING: 80,
    F_DAY: 40,
    F_NIGHT: 10,
    F_NIGHT_START: "22:30",
    F_NIGHT_END: "06:30",
    F_NIGHT_RAMP: 60,
    F_MIN: MIN_BRIGHTNESS,
    F_MAX: MAX_BRIGHTNESS,
}
ENVIRONMENT_FIELDS: Final[dict[str, Any]] = {
    F_WINDOWS: True,
    F_ORIENTATION: None,
    F_EXPOSURE: "normal",
    F_DAYLIGHT_SENSITIVITY: 100,
    F_LUX_SENSOR: None,
    # None: outdoor for a sensor set globally, indoor for a room's own sensor
    F_LUX_PLACEMENT: None,
    F_LUX_FULL: None,  # None: the placement's default
}
BEHAVIOUR_FIELDS: Final[dict[str, Any]] = {
    F_FACTOR: DEFAULT_FACTOR,
    F_SOLAR_RESPONSE: 100,
    F_NIGHT_BEHAVIOUR: NIGHT_FOLLOW,
}
# Every field a profile can hold, with the neutral defaults.
PROFILE_DEFAULTS: Final[dict[str, Any]] = {
    **ENGINE_FIELDS,
    **AMBIENCE_FIELDS,
    **ENVIRONMENT_FIELDS,
    **BEHAVIOUR_FIELDS,
}
PROFILE_FIELDS: Final = tuple(PROFILE_DEFAULTS)

# Light only (associations / preferences, not profile values):
F_AREA: Final = "area_id"  # manual room association
F_FUNCTION: Final = "function"  # functional profile of the light
F_CALIBRATION_FACTOR: Final = "calibration_factor"  # perceived output vs documented lumens

# ------------------------------------------------------------- functions

FUNCTIONS: Final = (
    "main",
    "ambient",
    "decorative",
    "indirect",
    "functional",
    "reading",
    "circulation",
    "work",
)
# Former function names → current names (configuration migration 1.3).
LEGACY_FUNCTIONS: Final = {"ceiling": "main", "led_strip": "decorative"}

# Built-in starting points (not measurements). Each function modulates the
# room: factor, its own floor / cap, how much it reacts to daylight, and what
# it does at night. Only uses that *need* light (functional, reading, work)
# have a floor above the room's: the others respect the room's night level.
# Users can change every value.
FUNCTION_DEFAULTS: Final[dict[str, dict[str, Any]]] = {
    # visibility first: follows the room fully
    "main": {F_FACTOR: 1.0, F_MIN: 1, F_MAX: 100, F_SOLAR_RESPONSE: 100},
    # visual comfort, never very bright
    "ambient": {F_FACTOR: 0.7, F_MIN: 1, F_MAX: 70, F_SOLAR_RESPONSE: 80},
    # stays low, day and evening
    "decorative": {F_FACTOR: 0.4, F_MIN: 1, F_MAX: 35, F_SOLAR_RESPONSE: 30},
    "indirect": {F_FACTOR: 0.8, F_MIN: 1, F_MAX: 80, F_SOLAR_RESPONSE: 80},
    # kitchen counter, bathroom mirror: always enough light to be useful
    "functional": {F_FACTOR: 1.0, F_MIN: 40, F_MAX: 100, F_SOLAR_RESPONSE: 50},
    # reading stays bright whatever the room's ambience
    "reading": {
        F_FACTOR: 1.0,
        F_MIN: 60,
        F_MAX: 100,
        F_SOLAR_RESPONSE: 30,
        F_NIGHT_BEHAVIOUR: NIGHT_KEEP,
    },
    # hallways, stairs: guided at night, quick to light up
    "circulation": {
        F_FACTOR: 0.8,
        F_MIN: 1,
        F_MAX: 80,
        F_SOLAR_RESPONSE: 100,
        F_TURN_ON_TRANSITION: 0.2,
    },
    "work": {
        F_FACTOR: 1.0,
        F_MIN: 60,
        F_MAX: 100,
        F_SOLAR_RESPONSE: 40,
        F_NIGHT_BEHAVIOUR: NIGHT_KEEP,
    },
}

# ------------------------------------------------------- engine settings

E_INTERVAL: Final = "interval"
E_THRESHOLD: Final = "threshold"
E_MAX_STEP: Final = "max_step"
E_AUTOMATIONS: Final = "automations"
E_SUN_SOURCE: Final = "sun_source"
E_FULL_ELEVATION: Final = "full_daylight_elevation"
AUTOMATIONS_SUSPEND: Final = "suspend"
AUTOMATIONS_IGNORE: Final = "ignore"
SUN_AUTO: Final = "auto"  # sun.sun, otherwise computed from HA's coordinates
SUN_ENTITY: Final = "sun_entity"  # sun.sun only (curve when unavailable)
SUN_COMPUTED: Final = "computed"  # always computed from HA's coordinates
SUN_SOURCES: Final = (SUN_AUTO, SUN_ENTITY, SUN_COMPUTED)
ENGINE_DEFAULTS: Final[dict[str, Any]] = {
    E_INTERVAL: 300,  # seconds between evaluations
    E_THRESHOLD: 2,  # % : smaller differences are not sent
    E_MAX_STEP: 10,  # % per evaluation for lights without native transitions
    E_AUTOMATIONS: AUTOMATIONS_SUSPEND,
    E_SUN_SOURCE: SUN_AUTO,
    E_FULL_ELEVATION: DEFAULT_FULL_ELEVATION,
}

# Top level keys of the stored configuration (config entry options).
C_ENABLED: Final = "enabled"  # master switch
C_GLOBAL: Final = "global"
C_ROOMS: Final = "rooms"
C_FUNCTIONS: Final = "functions"
C_LIGHTS: Final = "lights"

NOTE_LINEAR: Final = "linear dimming approximation"
NOTE_TOO_WEAK: Final = "light too weak for the requested flux"
NOTE_NO_LUMENS: Final = "no lumen data: not calibrated"
NOTE_COLOUR: Final = "colour mode: not calibrated"
NOTE_STRIP: Final = "strip: documented flux is for the documented length"
NOTE_FALLBACK: Final = "solar data unavailable: hourly curve used"
NOTE_FUNCTION_FLOOR: Final = "function minimum above the room maximum: function wins"

BASE_SOLAR: Final = "solar"
BASE_CURVE: Final = "curve"
BASE_FALLBACK: Final = "curve_fallback"


def default_config() -> dict[str, Any]:
    """Configuration of a fresh installation / after migration (disabled)."""
    return {C_ENABLED: False, C_GLOBAL: {}, C_ROOMS: {}, C_FUNCTIONS: {}, C_LIGHTS: {}}


def migrate_config(config: dict[str, Any]) -> dict[str, Any]:
    """0.7 → 0.8 (solar engine).

    * legacy functions are renamed (ceiling → main, led_strip → decorative);
    * the global level switches to the solar mode (its curve stays the
      fallback);
    * a room, function or light that had its *own* curve keeps it, in curve
      mode: that choice was explicit.
    """
    config = copy.deepcopy({**default_config(), **config})
    for section in (C_ROOMS, C_FUNCTIONS, C_LIGHTS):
        for partial in (config.get(section) or {}).values():
            if isinstance(partial, dict) and partial.get(F_CURVE) and F_MODE not in partial:
                partial[F_MODE] = MODE_CURVE
    functions = dict(config.get(C_FUNCTIONS) or {})
    for old, new in LEGACY_FUNCTIONS.items():
        if old in functions:
            functions.setdefault(new, functions.pop(old))
    config[C_FUNCTIONS] = functions
    lights = {}
    for entity_id, stored in (config.get(C_LIGHTS) or {}).items():
        partial = dict(stored)
        if partial.get(F_FUNCTION) in LEGACY_FUNCTIONS:
            partial[F_FUNCTION] = LEGACY_FUNCTIONS[partial[F_FUNCTION]]
        lights[entity_id] = partial
    config[C_LIGHTS] = lights
    return config


def overrides(partial: dict[str, Any] | None) -> dict[str, Any]:
    """The profile fields actually set in a partial configuration."""
    if not partial:
        return {}
    return {
        key: value for key, value in partial.items() if key in PROFILE_FIELDS and value is not None
    }


def has_custom_settings(partial: dict[str, Any] | None, light: bool = False) -> bool:
    """Whether a level overrides anything (associations are not settings)."""
    values = overrides(partial)
    if values.get(F_FACTOR) is not None and float(values[F_FACTOR]) == DEFAULT_FACTOR:
        values.pop(F_FACTOR)
    if values:
        return True
    if light and partial:
        calibration = partial.get(F_CALIBRATION_FACTOR)
        return calibration is not None and float(calibration) != DEFAULT_FACTOR
    return False


def engine_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Global-only engine settings with defaults."""
    stored = config.get(C_GLOBAL) or {}
    settings = dict(ENGINE_DEFAULTS)
    settings.update({key: stored[key] for key in ENGINE_DEFAULTS if stored.get(key) is not None})
    return settings


def function_profile(config: dict[str, Any], function: str | None) -> dict[str, Any]:
    """Settings of a function: user settings over its built-in defaults."""
    if not function:
        return {}
    return {
        **FUNCTION_DEFAULTS.get(function, {}),
        **overrides((config.get(C_FUNCTIONS) or {}).get(function)),
    }


# ----------------------------------------------------------- night schedule


def night_weight(local_time: datetime, start: str, end: str, ramp_minutes: float) -> float:
    """0 (awake) → 1 (night), progressive over ``ramp_minutes``.

    The ramp ends at ``start`` (evening) and starts at ``end`` (morning).
    Wall-clock minutes are used, like the curves, so DST changes simply shift
    the schedule with the clock.
    """
    try:
        start_m, end_m = parse_time(start), parse_time(end)
    except CurveError, TypeError:
        return 0.0
    if start_m == end_m:
        return 0.0
    minute = local_time.hour * 60 + local_time.minute + local_time.second / 60
    day = 1440.0
    night_length = (end_m - start_m) % day
    since_start = (minute - start_m) % day
    if since_start < night_length:
        return 1.0
    ramp = max(0.0, min(float(ramp_minutes), (day - night_length) / 2))
    if ramp <= 0:
        return 0.0
    before_start = (start_m - minute) % day
    if before_start <= ramp:
        return smoothstep(1 - before_start / ramp)
    after_end = (minute - end_m) % day
    if after_end < ramp:
        return smoothstep(1 - after_end / ramp)
    return 0.0


# ------------------------------------------------------------------ results


@dataclass(slots=True, frozen=True)
class HardwareLimits:
    """What the brightness computation needs from the hardware layer."""

    max_lumens: float | None = None  # documented nominal flux (lm)
    lumens_confidence: str | None = None  # measured / manufacturer / estimate…
    min_brightness_pct: float | None = None  # documented minimum level
    is_strip: bool = False


@dataclass(slots=True, frozen=True)
class Conditions:
    """What the computation depends on besides the profile."""

    local_time: datetime
    sun: SunPosition | None = None
    full_elevation: float = DEFAULT_FULL_ELEVATION


@dataclass(slots=True)
class BrightnessTarget:
    """Every step of the computation (UI, sensors, diagnostics)."""

    base: float
    factor: float
    factored: float
    limited: float
    final: int
    source: str = BASE_CURVE  # solar / curve / curve_fallback
    minimum: float = MIN_BRIGHTNESS
    maximum: float = MAX_BRIGHTNESS
    sun: SunPosition | None = None
    daylight: DaylightEstimate | None = None
    solar_response: float = 1.0
    daylight_effective: float = 0.0
    awake: float | None = None
    night_weight: float = 0.0
    night_level: float | None = None
    calibrated: float | None = None
    estimated_lumens: float | None = None  # an estimate, never a measurement
    lumens_confidence: str | None = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """Trace of the computation."""
        sun = self.sun
        return {
            "source": self.source,
            "sun_elevation": sun.elevation if sun else None,
            "sun_azimuth": sun.azimuth if sun else None,
            "sun_phase": sun.phase if sun else None,
            "daylight": self.daylight.as_dict() if self.daylight else None,
            "solar_response": self.solar_response,
            "daylight_effective": round(self.daylight_effective, 3),
            "awake_level": None if self.awake is None else round(self.awake, 1),
            "night_weight": round(self.night_weight, 3),
            "night_level": self.night_level,
            "base": round(self.base, 1),
            "factor": self.factor,
            "factored": round(self.factored, 1),
            "limits": [self.minimum, self.maximum],
            "limited": round(self.limited, 1),
            "calibrated": self.calibrated,
            "estimated_lumens": self.estimated_lumens,
            "lumens_confidence": self.lumens_confidence,
            "final": self.final,
            "notes": self.notes,
        }


@dataclass(slots=True)
class EffectiveProfile:
    """Profile of one light after inheritance."""

    values: dict[str, Any]
    sources: dict[str, str]
    level: str
    area_id: str | None
    factor: float = DEFAULT_FACTOR
    curve: BrightnessCurve = field(default_factory=BrightnessCurve.default)
    function: str | None = None
    calibration_factor: float = DEFAULT_FACTOR
    room: RoomExposure = field(default_factory=RoomExposure)
    notes: list[str] = field(default_factory=list)

    def __getitem__(self, key: str) -> Any:
        return self.values[key]

    @property
    def min_brightness(self) -> float:
        """Effective minimum (%)."""
        return float(self.values[F_MIN])

    @property
    def max_brightness(self) -> float:
        """Effective maximum (%), never below the minimum."""
        return max(float(self.values[F_MAX]), self.min_brightness)

    @property
    def solar_response(self) -> float:
        """0 → 1."""
        return min(1.0, max(0.0, float(self.values[F_SOLAR_RESPONSE]) / 100))

    @property
    def lux_sensor(self) -> str | None:
        """Light sensor measuring this profile's daylight, if any."""
        return self.values.get(F_LUX_SENSOR) or None

    @property
    def lux_placement(self) -> str:
        """Where the sensor is: as set, else indoor for a room's own sensor, outdoor otherwise."""
        placement = self.values.get(F_LUX_PLACEMENT)
        if placement in (LUX_OUTDOOR, LUX_INDOOR) and self.sources.get(
            F_LUX_PLACEMENT
        ) == self.sources.get(F_LUX_SENSOR):
            return str(placement)
        return LUX_INDOOR if self.sources.get(F_LUX_SENSOR) == LEVEL_ROOM else LUX_OUTDOOR

    @property
    def lux_full(self) -> float | None:
        """Full daylight level set with the sensor (None: the placement's default)."""
        if self.sources.get(F_LUX_FULL) != self.sources.get(F_LUX_SENSOR):
            return None
        value = self.values.get(F_LUX_FULL)
        return float(value) if value else None

    def target(
        self,
        conditions: Conditions | datetime,
        hardware: HardwareLimits | None = None,
        white_mode: bool = True,
        lux: LuxReading | str | None = None,
    ) -> BrightnessTarget:
        """Target brightness (steps 1 → 5 of the module doc).

        ``lux``: the reading of the profile's light sensor, or why it cannot be
        used (a note; the sun estimate is used instead).
        """
        if isinstance(conditions, datetime):
            conditions = Conditions(conditions, None)
        result = self._base(conditions, lux if isinstance(lux, LuxReading) else None)
        if isinstance(lux, str):
            result.notes.append(lux)
        result.factor = self.factor
        result.factored = result.base * self.factor
        result.minimum, result.maximum = self.min_brightness, self.max_brightness
        result.limited = min(result.maximum, max(result.minimum, result.factored))
        result.notes.extend(self.notes)
        level = result.limited
        if self.values[F_CALIBRATION]:
            level = calibrate(self, result.limited, hardware, white_mode, result)
        lowest: float = MIN_BRIGHTNESS
        if hardware and hardware.min_brightness_pct:
            lowest = max(lowest, hardware.min_brightness_pct)
        result.final = int(min(MAX_BRIGHTNESS, max(lowest, round(level))))
        if self.values[F_CALIBRATION] and result.calibrated is not None and hardware:
            effective = (hardware.max_lumens or 0) * self.calibration_factor
            result.estimated_lumens = round(result.final / 100 * effective)
            result.lumens_confidence = hardware.lumens_confidence
        return result

    def _base(self, conditions: Conditions, lux: LuxReading | None = None) -> BrightnessTarget:
        """Step 1: solar model (daylight measured or estimated), or the 24 h curve."""
        solar = self.values[F_MODE] == MODE_SOLAR
        if not solar or (conditions.sun is None and lux is None):
            value = self.curve.value_at(conditions.local_time)
            result = BrightnessTarget(value, 1.0, value, value, 0)
            result.source = BASE_FALLBACK if solar else BASE_CURVE
            if solar:
                result.notes.append(NOTE_FALLBACK)
            return result
        if lux is not None and (doubt := lux_implausible(lux, conditions.sun)):
            lux = None  # the sun estimate instead, with the reason
            notes = [doubt]
        else:
            notes = []
        if lux is not None:
            daylight = daylight_from_lux(lux, self.room, conditions.sun, conditions.full_elevation)
        else:
            assert conditions.sun is not None
            daylight = estimate_daylight(conditions.sun, self.room, conditions.full_elevation)
        effective = daylight.value * self.solar_response
        evening, day = float(self.values[F_EVENING]), float(self.values[F_DAY])
        awake = evening + (day - evening) * effective
        behaviour = self.values[F_NIGHT_BEHAVIOUR]
        weight = 0.0
        night = float(self.values[F_NIGHT])
        if behaviour != NIGHT_KEEP:
            weight = night_weight(
                conditions.local_time,
                self.values[F_NIGHT_START],
                self.values[F_NIGHT_END],
                self.values[F_NIGHT_RAMP],
            )
        if behaviour == NIGHT_MINIMUM:
            night = MIN_BRIGHTNESS  # → the effective minimum at step 3
        base = awake * (1 - weight) + night * weight
        return BrightnessTarget(
            base,
            1.0,
            base,
            base,
            0,
            source=BASE_SOLAR,
            sun=conditions.sun,
            daylight=daylight,
            solar_response=self.solar_response,
            daylight_effective=effective,
            awake=awake,
            night_weight=weight,
            night_level=night if behaviour != NIGHT_KEEP else None,
            notes=notes,
        )


def calibrate(
    profile: EffectiveProfile,
    limited: float,
    hardware: HardwareLimits | None,
    white_mode: bool,
    result: BrightnessTarget,
) -> float:
    """Step 4: convert a share of the reference flux into this light's level.

    The value (after factor and limits) is read as a percentage of the
    profile's reference flux (``reference_lumens``, 800 lm by default). With the
    documented maximum flux of the light, the level giving that flux is
    computed. The light's output is assumed proportional to its level (linear
    dimming): this is an approximation — real dimming curves are rarely
    published — and is reported as such. Lumens are rated in white, so the
    conversion is skipped in colour modes; for strips the documented flux is
    the one of the documented length. The confidence of the lumen value
    (measured, manufacturer, estimate…) is reported with the result.
    """
    if not white_mode:
        result.notes.append(NOTE_COLOUR)
        return limited
    if hardware is None or not hardware.max_lumens:
        result.notes.append(NOTE_NO_LUMENS)
        return limited
    effective_max = hardware.max_lumens * profile.calibration_factor
    if effective_max <= 0:
        result.notes.append(NOTE_NO_LUMENS)
        return limited
    desired = limited / 100 * float(profile.values[F_REFERENCE_LUMENS])
    level = desired / effective_max * 100
    result.notes.append(NOTE_LINEAR)
    if hardware.is_strip:
        result.notes.append(NOTE_STRIP)
    if level > MAX_BRIGHTNESS:
        result.notes.append(NOTE_TOO_WEAK)
    result.calibrated = round(level, 2)
    return level


# --------------------------------------------------------------- resolution


@dataclass(slots=True, frozen=True)
class _Layers:
    """What each level stores for one light (partial dictionaries)."""

    light_partial: dict[str, Any]
    function: str | None
    global_cfg: dict[str, Any]
    room_cfg: dict[str, Any]
    user_function: dict[str, Any]
    builtin_function: dict[str, Any]
    light_cfg: dict[str, Any]

    def chain(self, levels: tuple[str, ...]) -> tuple[tuple[str, dict[str, Any]], ...]:
        by_level = {
            LEVEL_LIGHT: self.light_cfg,
            LEVEL_FUNCTION: self.user_function,
            LEVEL_BUILTIN: self.builtin_function,
            LEVEL_ROOM: self.room_cfg,
            LEVEL_GLOBAL: self.global_cfg,
        }
        return tuple((level, by_level[level]) for level in levels)


def _layers(config: dict[str, Any], entity_id: str, area_id: str | None) -> _Layers:
    light_partial = (config.get(C_LIGHTS) or {}).get(entity_id) or {}
    function = light_partial.get(F_FUNCTION) or None
    return _Layers(
        light_partial=light_partial,
        function=function,
        global_cfg=overrides(config.get(C_GLOBAL)),
        room_cfg=overrides((config.get(C_ROOMS) or {}).get(area_id)) if area_id else {},
        user_function=overrides((config.get(C_FUNCTIONS) or {}).get(function)) if function else {},
        builtin_function=dict(FUNCTION_DEFAULTS.get(function, {})) if function else {},
        light_cfg=overrides(light_partial),
    )


# Inheritance chain of each group of settings (most specific first).
_RULES: Final = (
    (ENGINE_FIELDS, (LEVEL_LIGHT, LEVEL_FUNCTION, LEVEL_BUILTIN, LEVEL_ROOM, LEVEL_GLOBAL)),
    (AMBIENCE_FIELDS, (LEVEL_LIGHT, LEVEL_ROOM, LEVEL_GLOBAL)),
    (ENVIRONMENT_FIELDS, (LEVEL_ROOM, LEVEL_GLOBAL)),
    (BEHAVIOUR_FIELDS, (LEVEL_LIGHT, LEVEL_FUNCTION, LEVEL_BUILTIN)),
)


def _inherit(layers: _Layers) -> tuple[dict[str, Any], dict[str, str]]:
    """Every field from the most specific level that sets it (or the default)."""
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for fields, levels in _RULES:
        chain = layers.chain(levels)
        for key in fields:
            for level, cfg in chain:
                if cfg.get(key) is not None:
                    values[key], sources[key] = cfg[key], level
                    break
            else:
                values[key], sources[key] = PROFILE_DEFAULTS[key], LEVEL_GLOBAL
    return values, sources


def _combine_limits(values: dict[str, Any], sources: dict[str, str], layers: _Layers) -> list[str]:
    """Room limits ∩ function limits; the function's floor wins; light replaces."""
    light_cfg, user = layers.light_cfg, layers.user_function
    if F_MIN in light_cfg and F_MAX in light_cfg:
        return []
    function_limits = {**layers.builtin_function, **user}
    low, high = float(values[F_MIN]), float(values[F_MAX])
    notes = []
    floor, cap = function_limits.get(F_MIN), function_limits.get(F_MAX)
    if F_MIN not in light_cfg and floor is not None and float(floor) > low:
        low = float(floor)
        sources[F_MIN] = LEVEL_FUNCTION if F_MIN in user else LEVEL_BUILTIN
    if F_MAX not in light_cfg and cap is not None and float(cap) < high:
        high = float(cap)
        sources[F_MAX] = LEVEL_FUNCTION if F_MAX in user else LEVEL_BUILTIN
    if low > high and F_MAX not in light_cfg:
        high = low
        sources[F_MAX] = LEVEL_FUNCTION if user else LEVEL_BUILTIN
        notes.append(NOTE_FUNCTION_FLOOR)
    values[F_MIN], values[F_MAX] = low, high
    return notes


def _reported_level(layers: _Layers) -> str:
    """The most specific level that customises this light."""
    if has_custom_settings(layers.light_partial, light=True):
        return LEVEL_LIGHT
    if layers.function:
        return LEVEL_FUNCTION
    return LEVEL_ROOM if layers.room_cfg else LEVEL_GLOBAL


def resolve_profile(
    config: dict[str, Any], entity_id: str, area_id: str | None
) -> EffectiveProfile:
    """Resolve the effective profile of a light (see the module doc)."""
    layers = _layers(config, entity_id, area_id)
    values, sources = _inherit(layers)
    notes = _combine_limits(values, sources, layers)
    try:
        curve = BrightnessCurve.from_config(values[F_CURVE])
    except CurveError:
        curve = BrightnessCurve.default()
    calibration_factor = layers.light_partial.get(F_CALIBRATION_FACTOR)
    sensitivity = values[F_DAYLIGHT_SENSITIVITY]
    return EffectiveProfile(
        values=values,
        sources=sources,
        level=_reported_level(layers),
        area_id=area_id,
        factor=max(0.0, float(values[F_FACTOR])),
        curve=curve,
        function=layers.function,
        calibration_factor=(
            DEFAULT_FACTOR if calibration_factor is None else max(0.01, float(calibration_factor))
        ),
        room=RoomExposure.from_config(
            values[F_WINDOWS],
            values[F_ORIENTATION],
            values[F_EXPOSURE],
            None if sensitivity is None else float(sensitivity) / 100,
        ),
        notes=notes,
    )


def profile_layers(config: dict[str, Any], entity_id: str, area_id: str | None) -> dict[str, Any]:
    """What each level contributes to a light (transparency / diagnostics)."""
    layers = _layers(config, entity_id, area_id)
    return {
        LEVEL_GLOBAL: layers.global_cfg,
        LEVEL_ROOM: {"area_id": area_id, **layers.room_cfg} if area_id else None,
        LEVEL_FUNCTION: {
            "name": layers.function,
            "builtin": layers.builtin_function,
            "custom": layers.user_function,
        }
        if layers.function
        else None,
        LEVEL_LIGHT: layers.light_cfg,
    }
