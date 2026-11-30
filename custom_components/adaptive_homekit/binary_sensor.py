# SPDX-License-Identifier: GPL-3.0-or-later
"""Binary sensors: pairing (global), Adaptive Lighting and suspension (per light)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util, slugify

from . import AdaptiveHomeKitConfigEntry
from .entity import AdaptiveHomeKitEntity, LightEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaptiveHomeKitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    bridge = entry.runtime_data
    entities: list[BinarySensorEntity] = [PairedBinarySensor(bridge)]
    for entity_id in bridge.entity_ids:
        caps = bridge.light_capabilities(entity_id)
        # kept for every exposed light: existing unique ids / automations
        entities.append(AdaptiveLightingBinarySensor(bridge, entity_id))
        if caps is None or caps.supports_brightness:
            entities.append(SuspendedBinarySensor(bridge, entity_id))
    async_add_entities(entities)


class PairedBinarySensor(AdaptiveHomeKitEntity, BinarySensorEntity):
    """On when at least one Apple device is paired with the bridge."""

    _attr_translation_key = "paired"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "paired")

    @property
    def is_on(self) -> bool:
        """Paired."""
        return self.bridge.paired

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Pairing details."""
        return {
            "running": self.bridge.running,
            "port": self.bridge.port,
            "setup_code": None if self.bridge.paired else self.bridge.pincode,
        }


class AdaptiveLightingBinarySensor(LightEntity, BinarySensorEntity):
    """Adaptive Lighting of the light (switched on/off in Apple Home)."""

    _time_dependent = True

    _attr_translation_key = "light_adaptive_lighting"

    def __init__(self, bridge: Any, entity_id: str) -> None:
        super().__init__(bridge, f"adaptive_{slugify(entity_id)}", entity_id)

    @property
    def is_on(self) -> bool:
        """Adaptive Lighting active."""
        accessory = self.accessory
        return bool(accessory and accessory.adaptive_active)

    @property
    def icon(self) -> str:
        """Icon."""
        return "mdi:theme-light-dark" if self.is_on else "mdi:lightbulb-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Compatibility, current target and schedule."""
        caps = self.bridge.light_capabilities(self.light_entity_id)
        accessory = self.accessory
        attrs: dict[str, Any] = {
            "light": self.light_entity_id,
            "exposed": accessory is not None,
            "compatibility": caps.adaptive_lighting.value if caps else "unknown",
        }
        if caps is not None:
            attrs.update(
                {
                    "unsupported_reason": caps.unsupported_reason,
                    "supported_color_modes": caps.supported_color_modes,
                    "min_kelvin": caps.min_kelvin,
                    "max_kelvin": caps.max_kelvin,
                    "supports_transition": caps.supports_transition,
                    "emulated": caps.emulated,
                }
            )
        if accessory is not None:
            attrs["target_kelvin"] = accessory.current_target_kelvin()
            attrs["last_disable_reason"] = accessory.last_disable_reason
            adaptive = accessory.adaptive
            if adaptive is not None and adaptive.transition is not None:
                attrs["schedule_start"] = dt_util.utc_from_timestamp(
                    adaptive.transition.transition_start_millis / 1000
                ).isoformat()
                attrs["schedule_end"] = dt_util.utc_from_timestamp(
                    adaptive.transition.end_millis / 1000
                ).isoformat()
        return attrs


class SuspendedBinarySensor(LightEntity, BinarySensorEntity):
    """On while Adaptive Brightness is suspended after a manual change."""

    _attr_translation_key = "light_suspended"

    def __init__(self, bridge: Any, entity_id: str) -> None:
        super().__init__(bridge, f"suspended_{slugify(entity_id)}", entity_id)

    def _controller(self) -> Any:
        accessory = self.accessory
        return accessory.brightness if accessory else None

    @property
    def is_on(self) -> bool:
        """Suspended."""
        controller = self._controller()
        return bool(controller and controller.active and controller.suspended)

    @property
    def icon(self) -> str:
        """Icon."""
        return "mdi:pause-circle-outline" if self.is_on else "mdi:play-circle-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Until when and why."""
        controller = self._controller()
        if controller is None or not self.is_on:
            return {}
        return {
            "until": controller.suspended_until.isoformat(),
            "reason": controller.suspend_reason,
            "source": controller.suspend_source,
        }
