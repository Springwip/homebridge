# SPDX-License-Identifier: GPL-3.0-or-later
"""Layout of the config entry options (configuration 1.4) and its migration.

::

    options = {
        "entities": [...], "bridge_enabled": ..., "transition": ...,  # bridge
        "lights": {                                                     # one light,
            "light.x": {                                                # every setting
                "min_kelvin": ..., "adaptive_lighting": ...,            # HomeKit / AL
                "function": ..., "factor": ..., "area_id": ...,         # Adaptive Brightness
            },
        },
        "adaptive_brightness": {"enabled", "global", "rooms", "functions"},  # shared profiles
    }

Before 1.4 the per-light settings lived in two places (``light_settings`` for
HomeKit / Adaptive Lighting, ``adaptive_brightness.lights`` for Adaptive
Brightness). The two sets of keys do not overlap, so they are merged as is.

Only this module knows the layout: the rest of the integration reads the
HomeKit settings of a light, or the Adaptive Brightness configuration (a view
in which ``lights`` holds the Adaptive Brightness keys, as the profile
resolver expects), and writes them back through the functions below.
"""

from __future__ import annotations

from collections.abc import Mapping
import copy
from typing import Any, Final

from .brightness_profiles import C_LIGHTS, default_config
from .const import (
    CONF_ADAPTIVE_BRIGHTNESS,
    CONF_ADAPTIVE_LIGHTING,
    CONF_EMULATE_COLOR_TEMP,
    CONF_LIGHT_SETTINGS,
    CONF_LIGHTS,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    CONF_TEMPERATURE_OFFSET,
)

# Settings that shape the HomeKit accessory (changing them rebuilds it).
HOMEKIT_LIGHT_KEYS: Final = frozenset(
    {
        CONF_MIN_KELVIN,
        CONF_MAX_KELVIN,
        CONF_TEMPERATURE_OFFSET,
        CONF_EMULATE_COLOR_TEMP,
        CONF_ADAPTIVE_LIGHTING,
    }
)


def _split(settings: Mapping[str, Any], homekit: bool) -> dict[str, Any]:
    return {k: v for k, v in settings.items() if (k in HOMEKIT_LIGHT_KEYS) is homekit}


def homekit_light_settings(options: Mapping[str, Any], entity_id: str) -> dict[str, Any]:
    """HomeKit / Adaptive Lighting settings of one light."""
    return _split((options.get(CONF_LIGHTS) or {}).get(entity_id) or {}, True)


def all_homekit_light_settings(options: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """HomeKit / Adaptive Lighting settings of every light."""
    return {
        entity_id: settings
        for entity_id, stored in (options.get(CONF_LIGHTS) or {}).items()
        if (settings := _split(stored, True))
    }


def brightness_config(options: Mapping[str, Any]) -> dict[str, Any]:
    """Adaptive Brightness configuration, with each light's Adaptive Brightness settings."""
    config = dict(options.get(CONF_ADAPTIVE_BRIGHTNESS) or default_config())
    config[C_LIGHTS] = {
        entity_id: settings
        for entity_id, stored in (options.get(CONF_LIGHTS) or {}).items()
        if (settings := _split(stored, False))
    }
    return config


def _merge_lights(
    current: Mapping[str, Any], updates: Mapping[str, Mapping[str, Any]], homekit: bool
) -> dict[str, dict[str, Any]]:
    """Replace one group of keys (HomeKit or brightness) of every light."""
    lights: dict[str, dict[str, Any]] = {}
    for entity_id in set(current) | set(updates):
        kept = _split(current.get(entity_id) or {}, not homekit)
        new = _split(updates.get(entity_id) or {}, homekit)
        if merged := {**kept, **new}:
            lights[entity_id] = merged
    return lights


def with_brightness_config(options: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
    """New options storing an Adaptive Brightness configuration (as returned above)."""
    stored = copy.deepcopy(dict(config))
    lights = stored.pop(C_LIGHTS, None) or {}
    return {
        **options,
        CONF_ADAPTIVE_BRIGHTNESS: stored,
        CONF_LIGHTS: _merge_lights(options.get(CONF_LIGHTS) or {}, lights, homekit=False),
    }


def with_homekit_light_settings(
    options: Mapping[str, Any], settings: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """New options storing the HomeKit / Adaptive Lighting settings of every light."""
    return {
        **options,
        CONF_LIGHTS: _merge_lights(options.get(CONF_LIGHTS) or {}, settings, homekit=True),
    }


def needs_reload(old: Mapping[str, Any], new: Mapping[str, Any]) -> bool:
    """Something else than Adaptive Brightness changed (the HomeKit server restarts).

    Adaptive Brightness settings are applied live, so that editing a curve
    never disconnects the Apple devices.
    """

    def homekit_part(options: Mapping[str, Any]) -> dict[str, Any]:
        part = {k: v for k, v in options.items() if k != CONF_ADAPTIVE_BRIGHTNESS}
        part[CONF_LIGHTS] = all_homekit_light_settings(options)
        return part

    return homekit_part(old) != homekit_part(new)


def migrate_to_1_4(options: Mapping[str, Any]) -> dict[str, Any]:
    """1.3 → 1.4: one ``lights`` section for every per-light setting."""
    migrated = copy.deepcopy(dict(options))
    lights: dict[str, dict[str, Any]] = dict(migrated.get(CONF_LIGHTS) or {})  # idempotent
    for entity_id, settings in (migrated.pop(CONF_LIGHT_SETTINGS, None) or {}).items():
        lights.setdefault(entity_id, {}).update(settings or {})  # nothing dropped
    brightness = dict(migrated.get(CONF_ADAPTIVE_BRIGHTNESS) or default_config())
    for entity_id, settings in (brightness.pop(C_LIGHTS, None) or {}).items():
        lights.setdefault(entity_id, {}).update(_split(settings or {}, False))
    migrated[CONF_ADAPTIVE_BRIGHTNESS] = brightness
    migrated[CONF_LIGHTS] = {entity_id: s for entity_id, s in lights.items() if s}
    return migrated
