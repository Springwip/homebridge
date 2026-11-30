"""Adaptive Brightness profiles: global → room → light resolution.

Configuration is stored as *partial* dictionaries. A key that is missing (or
``None``) at one level is inherited from the level above:

    light (individual)  →  room (Home Assistant area)  →  global  →  defaults

Because each level only stores what it overrides, editing a parent never
overwrites the customisations of a child.

The target brightness is computed in a fixed, documented order so that no
factor or limit is ever applied twice:

1. value of the effective curve at the current local time;
2. multiplied by the light's factor (individual level only);
3. limited to the effective profile's [min, max];
4. limited to what the device accepts (1–100 %, never 0: Adaptive Brightness
   never turns a light off).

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
}
PROFILE_FIELDS: Final = tuple(PROFILE_DEFAULTS)

# Light only: multiplier applied to the curve value.
F_FACTOR: Final = "factor"
DEFAULT_FACTOR: Final = 1.0
# Light only, not a profile value: manual room association (area id).
F_AREA: Final = "area_id"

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
C_LIGHTS: Final = "lights"


def default_config() -> dict[str, Any]:
    """Configuration of a fresh installation / after migration (disabled)."""
    return {C_ENABLED: False, C_GLOBAL: {}, C_ROOMS: {}, C_LIGHTS: {}}


def overrides(partial: dict[str, Any] | None) -> dict[str, Any]:
    """The profile fields actually set in a partial configuration."""
    if not partial:
        return {}
    return {
        key: value for key, value in partial.items() if key in PROFILE_FIELDS and value is not None
    }


def has_custom_settings(partial: dict[str, Any] | None, light: bool = False) -> bool:
    """Whether a level overrides anything."""
    if overrides(partial):
        return True
    if light and partial:
        factor = partial.get(F_FACTOR)
        return factor is not None and float(factor) != DEFAULT_FACTOR
    return False


def engine_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Global-only engine settings with defaults."""
    stored = config.get(C_GLOBAL) or {}
    settings = dict(ENGINE_DEFAULTS)
    settings.update({key: stored[key] for key in ENGINE_DEFAULTS if stored.get(key) is not None})
    return settings


@dataclass(slots=True)
class BrightnessTarget:
    """Every step of the computation (shown in the UI and diagnostics)."""

    curve: float
    factor: float
    factored: float
    limited: float
    final: int


@dataclass(slots=True)
class EffectiveProfile:
    """Profile of one light after inheritance."""

    values: dict[str, Any]
    sources: dict[str, str]
    level: str
    area_id: str | None
    factor: float = DEFAULT_FACTOR
    curve: BrightnessCurve = field(default_factory=BrightnessCurve.default)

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

    def target(self, local_time: datetime) -> BrightnessTarget:
        """Target brightness at a local time (steps 1 → 4 of the module doc)."""
        curve_value = self.curve.value_at(local_time)
        factored = curve_value * self.factor
        limited = min(self.max_brightness, max(self.min_brightness, factored))
        final = int(min(MAX_BRIGHTNESS, max(MIN_BRIGHTNESS, round(limited))))
        return BrightnessTarget(curve_value, self.factor, factored, limited, final)


def resolve_profile(
    config: dict[str, Any], entity_id: str, area_id: str | None
) -> EffectiveProfile:
    """Resolve the effective profile of a light (individual > room > global)."""
    global_cfg = overrides(config.get(C_GLOBAL))
    room_cfg = overrides((config.get(C_ROOMS) or {}).get(area_id)) if area_id else {}
    light_partial = (config.get(C_LIGHTS) or {}).get(entity_id) or {}
    light_cfg = overrides(light_partial)

    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for key, default in PROFILE_DEFAULTS.items():
        for level, cfg in (
            (LEVEL_LIGHT, light_cfg),
            (LEVEL_ROOM, room_cfg),
            (LEVEL_GLOBAL, global_cfg),
        ):
            if key in cfg:
                values[key], sources[key] = cfg[key], level
                break
        else:
            values[key], sources[key] = default, LEVEL_GLOBAL

    if has_custom_settings(light_partial, light=True):
        level = LEVEL_LIGHT
    elif room_cfg:
        level = LEVEL_ROOM
    else:
        level = LEVEL_GLOBAL

    try:
        curve = BrightnessCurve.from_config(values[F_CURVE])
    except CurveError:
        curve = BrightnessCurve.default()
    factor = light_partial.get(F_FACTOR)
    return EffectiveProfile(
        values=values,
        sources=sources,
        level=level,
        area_id=area_id,
        factor=DEFAULT_FACTOR if factor is None else max(0.0, float(factor)),
        curve=curve,
    )
