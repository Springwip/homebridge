"""Adaptive Brightness profiles: global → room → function → light resolution.

Configuration is stored as *partial* dictionaries. A key that is missing (or
``None``) at one level is inherited from the level above:

    light (individual) → function (ceiling, ambient…) → room (HA area) → global → defaults

Each level only stores what it overrides, so editing a parent never
overwrites the customisations of a child.

Responsibilities are kept separate:

* **hardware** characteristics (model, lumens, watts, limits) come from the
  device library and are never stored here;
* the **function** (ceiling light, reading lamp, LED strip…) and the **room**
  are profiles;
* **individual preferences** (min/max, factor, calibration factor, curve)
  live in the light level.

The target brightness is computed in a fixed order; each factor and each
limit is applied exactly once:

1. value of the effective curve at the current local time;
2. × the brightness factor (light, otherwise function, otherwise 1.0);
3. limited to the effective profile's [min, max] (preferences);
4. optional lumen calibration: the value is read as a share of a reference
   flux and converted to the light's own level from its documented lumens
   (approximation, see :func:`calibrate`);
5. limited to what the device accepts (its documented minimum, 1–100 %,
   never 0: Adaptive Brightness never turns a light off).

A factor above 1.0 makes a light brighter than its room curve, but never
above the effective maximum: a reading lamp that must exceed the room maximum
needs its own ``max_brightness``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final

from .brightness_curve import (
    DEFAULT_CURVE_CONFIG,
    MAX_BRIGHTNESS,
    MIN_BRIGHTNESS,
    BrightnessCurve,
    CurveError,
)

LEVEL_GLOBAL: Final = "global"
LEVEL_ROOM: Final = "room"
LEVEL_FUNCTION: Final = "function"
LEVEL_LIGHT: Final = "light"

# Profile fields that every level can override, with their built-in defaults.
F_ENABLED: Final = "enabled"
F_ON_TURN_ON: Final = "on_turn_on"
F_CONTINUOUS: Final = "continuous"
F_CURVE: Final = "curve"
F_MIN: Final = "min_brightness"
F_MAX: Final = "max_brightness"
F_TRANSITION: Final = "transition"
F_TURN_ON_TRANSITION: Final = "turn_on_transition"
F_SUSPEND_MINUTES: Final = "suspend_minutes"
F_RESUME_ON_TURN_ON: Final = "resume_on_turn_on"
F_CALIBRATION: Final = "calibration"  # use the lumens of the hardware
F_REFERENCE_LUMENS: Final = "reference_lumens"  # flux that the curve's 100 % stands for

PROFILE_DEFAULTS: Final[dict[str, Any]] = {
    F_ENABLED: True,
    F_ON_TURN_ON: True,
    F_CONTINUOUS: True,
    F_CURVE: DEFAULT_CURVE_CONFIG,
    F_MIN: MIN_BRIGHTNESS,
    F_MAX: MAX_BRIGHTNESS,
    F_TRANSITION: 300,  # seconds, continuous adjustments
    F_TURN_ON_TRANSITION: 0.5,  # seconds, applied when a light turns on
    F_SUSPEND_MINUTES: 120,
    F_RESUME_ON_TURN_ON: True,
    F_CALIBRATION: False,
    F_REFERENCE_LUMENS: 800,
}
PROFILE_FIELDS: Final = tuple(PROFILE_DEFAULTS)

# Light and function levels: multiplier applied to the curve value.
F_FACTOR: Final = "factor"
DEFAULT_FACTOR: Final = 1.0
# Light only (preferences, not profile values):
F_AREA: Final = "area_id"  # manual room association
F_FUNCTION: Final = "function"  # functional profile of the light
F_CALIBRATION_FACTOR: Final = "calibration_factor"  # perceived output vs documented lumens

FUNCTIONS: Final = ("ceiling", "ambient", "reading", "led_strip", "indirect")

# Engine settings (global level only).
E_INTERVAL: Final = "interval"
E_THRESHOLD: Final = "threshold"
E_MAX_STEP: Final = "max_step"
E_AUTOMATIONS: Final = "automations"
AUTOMATIONS_SUSPEND: Final = "suspend"
AUTOMATIONS_IGNORE: Final = "ignore"
ENGINE_DEFAULTS: Final[dict[str, Any]] = {
    E_INTERVAL: 300,  # seconds between evaluations
    E_THRESHOLD: 2,  # % : smaller differences are not sent
    E_MAX_STEP: 10,  # % per evaluation for lights without native transitions
    E_AUTOMATIONS: AUTOMATIONS_SUSPEND,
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


def default_config() -> dict[str, Any]:
    """Configuration of a fresh installation / after migration (disabled)."""
    return {C_ENABLED: False, C_GLOBAL: {}, C_ROOMS: {}, C_FUNCTIONS: {}, C_LIGHTS: {}}


def overrides(partial: dict[str, Any] | None) -> dict[str, Any]:
    """The profile fields actually set in a partial configuration."""
    if not partial:
        return {}
    return {
        key: value for key, value in partial.items() if key in PROFILE_FIELDS and value is not None
    }


def _factor_of(partial: dict[str, Any] | None) -> float | None:
    if not partial or partial.get(F_FACTOR) is None:
        return None
    return float(partial[F_FACTOR])


def has_custom_settings(partial: dict[str, Any] | None, light: bool = False) -> bool:
    """Whether a level overrides anything (associations are not settings)."""
    if overrides(partial):
        return True
    if partial:
        factor = _factor_of(partial)
        if factor is not None and factor != DEFAULT_FACTOR:
            return True
        if light:
            calibration = partial.get(F_CALIBRATION_FACTOR)
            return calibration is not None and float(calibration) != DEFAULT_FACTOR
    return False


def engine_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Global-only engine settings with defaults."""
    stored = config.get(C_GLOBAL) or {}
    settings = dict(ENGINE_DEFAULTS)
    settings.update({key: stored[key] for key in ENGINE_DEFAULTS if stored.get(key) is not None})
    return settings


@dataclass(slots=True, frozen=True)
class HardwareLimits:
    """What the brightness computation needs from the hardware layer."""

    max_lumens: float | None = None  # documented nominal flux (lm)
    lumens_confidence: str | None = None
    min_brightness_pct: float | None = None  # documented minimum level
    is_strip: bool = False


@dataclass(slots=True)
class BrightnessTarget:
    """Every step of the computation (shown in the UI and diagnostics)."""

    curve: float
    factor: float
    factored: float
    limited: float
    final: int
    calibrated: float | None = None
    estimated_lumens: float | None = None  # an estimate, never a measurement
    notes: list[str] = field(default_factory=list)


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

    def target(
        self,
        local_time: datetime,
        hardware: HardwareLimits | None = None,
        white_mode: bool = True,
    ) -> BrightnessTarget:
        """Target brightness at a local time (steps 1 → 5 of the module doc)."""
        curve_value = self.curve.value_at(local_time)
        factored = curve_value * self.factor
        limited = min(self.max_brightness, max(self.min_brightness, factored))
        result = BrightnessTarget(curve_value, self.factor, factored, limited, 0)
        level = limited
        if self.values[F_CALIBRATION]:
            level = calibrate(self, limited, hardware, white_mode, result)
        lowest = MIN_BRIGHTNESS
        if hardware and hardware.min_brightness_pct:
            lowest = max(lowest, hardware.min_brightness_pct)
        result.final = int(min(MAX_BRIGHTNESS, max(lowest, round(level))))
        if self.values[F_CALIBRATION] and result.calibrated is not None and hardware:
            effective = (hardware.max_lumens or 0) * self.calibration_factor
            result.estimated_lumens = round(result.final / 100 * effective)
        return result


def calibrate(
    profile: EffectiveProfile,
    limited: float,
    hardware: HardwareLimits | None,
    white_mode: bool,
    result: BrightnessTarget,
) -> float:
    """Step 4: convert a share of the reference flux into this light's level.

    The curve value (after factor and limits) is read as a percentage of the
    profile's reference flux (``reference_lumens``, 800 lm by default). With the
    documented maximum flux of the light, the level giving that flux is
    computed. The light's output is assumed proportional to its level (linear
    dimming): this is an approximation — real dimming curves are rarely
    published — and is reported as such. Lumens are rated in white, so the
    conversion is skipped in colour modes; for strips the documented flux is
    the one of the documented length.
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


def resolve_profile(
    config: dict[str, Any], entity_id: str, area_id: str | None
) -> EffectiveProfile:
    """Resolve the effective profile of a light (light > function > room > global)."""
    light_partial = (config.get(C_LIGHTS) or {}).get(entity_id) or {}
    function = light_partial.get(F_FUNCTION) or None
    function_partial = (config.get(C_FUNCTIONS) or {}).get(function) or {} if function else {}
    global_cfg = overrides(config.get(C_GLOBAL))
    room_cfg = overrides((config.get(C_ROOMS) or {}).get(area_id)) if area_id else {}
    function_cfg = overrides(function_partial)
    light_cfg = overrides(light_partial)

    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    chain = (
        (LEVEL_LIGHT, light_cfg),
        (LEVEL_FUNCTION, function_cfg),
        (LEVEL_ROOM, room_cfg),
        (LEVEL_GLOBAL, global_cfg),
    )
    for key, default in PROFILE_DEFAULTS.items():
        for level, cfg in chain:
            if key in cfg:
                values[key], sources[key] = cfg[key], level
                break
        else:
            values[key], sources[key] = default, LEVEL_GLOBAL

    light_factor = _factor_of(light_partial)
    function_factor = _factor_of(function_partial)
    if light_factor is not None:
        factor, sources[F_FACTOR] = light_factor, LEVEL_LIGHT
    elif function_factor is not None:
        factor, sources[F_FACTOR] = function_factor, LEVEL_FUNCTION
    else:
        factor, sources[F_FACTOR] = DEFAULT_FACTOR, LEVEL_GLOBAL

    if has_custom_settings(light_partial, light=True):
        level = LEVEL_LIGHT
    elif function_cfg or (function_factor is not None and function_factor != DEFAULT_FACTOR):
        level = LEVEL_FUNCTION
    elif room_cfg:
        level = LEVEL_ROOM
    else:
        level = LEVEL_GLOBAL

    try:
        curve = BrightnessCurve.from_config(values[F_CURVE])
    except CurveError:
        curve = BrightnessCurve.default()
    calibration_factor = light_partial.get(F_CALIBRATION_FACTOR)
    return EffectiveProfile(
        values=values,
        sources=sources,
        level=level,
        area_id=area_id,
        factor=max(0.0, factor),
        curve=curve,
        function=function,
        calibration_factor=(
            DEFAULT_FACTOR if calibration_factor is None else max(0.01, float(calibration_factor))
        ),
    )
