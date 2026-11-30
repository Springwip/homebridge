# SPDX-License-Identifier: GPL-3.0-or-later
"""Aggregated state of a bridge and of its rooms.

One place computes the counters shown by the global sensors, the room
sensors, the configuration overview and the diagnostics, so they always agree.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from .brightness_profiles import C_ROOMS, overrides
from .presence import vacancy

if TYPE_CHECKING:
    from .bridge import AdaptiveHomeKitBridge

ROOM_ACTIVE: Final = "active"
ROOM_PARTIAL: Final = "partial"
ROOM_SUSPENDED: Final = "suspended"
ROOM_INACTIVE: Final = "inactive"
ROOM_STATES: Final = (ROOM_ACTIVE, ROOM_PARTIAL, ROOM_SUSPENDED, ROOM_INACTIVE)


@dataclass(slots=True, frozen=True)
class LightsSummary:
    """Who does what, for a set of exposed lights (sorted entity ids)."""

    lights: list[str]
    al_compatible: list[str]  # Adaptive Lighting offered to HomeKit
    al_active: list[str]  # Adaptive Lighting switched on in Apple Home
    ab_compatible: list[str]  # brightness can be managed
    ab_controlled: list[str]  # Adaptive Brightness active and not suspended
    ab_suspended: list[str]  # suspended after a manual change


def summarize(bridge: AdaptiveHomeKitBridge, entity_ids: list[str] | None = None) -> LightsSummary:
    """Summary of the bridge's lights (or of a subset, e.g. a room)."""
    lights = sorted(bridge.entity_ids if entity_ids is None else entity_ids)
    al_compatible, al_active, ab_compatible, controlled, suspended = [], [], [], [], []
    for entity_id in lights:
        accessory = bridge.accessories.get(entity_id)
        if accessory is None:
            continue
        if accessory.adaptive is not None:
            al_compatible.append(entity_id)
        if accessory.adaptive_active:
            al_active.append(entity_id)
        controller = accessory.brightness
        if controller is None:
            continue
        ab_compatible.append(entity_id)
        if controller.controlling:
            controlled.append(entity_id)
        elif controller.active and controller.suspended:
            suspended.append(entity_id)
    return LightsSummary(lights, al_compatible, al_active, ab_compatible, controlled, suspended)


def room_status(bridge: AdaptiveHomeKitBridge, area_id: str) -> dict[str, Any]:
    """Adaptive state of a room: active / partial / suspended / inactive."""
    lights = bridge.room_lights(area_id)
    summary = summarize(bridge, lights)
    compatible = []
    for entity_id in lights:  # also lights whose accessory is not running
        caps = bridge.light_capabilities(entity_id)
        if caps is not None and (caps.supports_brightness or caps.offers_adaptive_lighting):
            compatible.append(entity_id)
    adaptive = set(summary.al_active) | set(summary.ab_controlled)
    if not adaptive:
        state = ROOM_SUSPENDED if summary.ab_suspended else ROOM_INACTIVE
    elif compatible and adaptive >= set(compatible):
        state = ROOM_ACTIVE
    else:
        state = ROOM_PARTIAL
    profile = bridge.room_profile(area_id)
    custom = bool(overrides((bridge.brightness_config.get(C_ROOMS) or {}).get(area_id)))
    target = profile.target(bridge.brightness_conditions())
    return {
        "state": state,
        "lights": summary.lights,
        "compatible": compatible,
        "adaptive_lighting": summary.al_active,
        "adaptive_brightness": summary.ab_controlled,
        "suspended": summary.ab_suspended,
        "profile": "room" if custom else "global",
        "target": target.final,
        "min_brightness": profile.min_brightness,
        "max_brightness": profile.max_brightness,
        "source": target.source,
        "sun_elevation": target.sun.elevation if target.sun else None,
        "daylight": round(target.daylight.value, 3) if target.daylight else None,
        "night_weight": round(target.night_weight, 3),
        "presence_sensor": profile.presence_sensor,
        "room_empty": vacancy(
            bridge.hass, profile.presence_sensor, "", profile.vacancy_delay, profile.vacancy_level
        )
        is not None,
    }
