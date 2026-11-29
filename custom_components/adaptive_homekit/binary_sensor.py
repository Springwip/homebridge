"""Binary sensors: pairing state and Adaptive Lighting state of each light."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import AdaptiveHomeKitConfigEntry
from .capabilities import LightCapabilities, detect_capabilities
from .entity import AdaptiveHomeKitEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaptiveHomeKitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up binary sensors."""
    bridge = entry.runtime_data
    entities: list[BinarySensorEntity] = [PairedBinarySensor(bridge)]
    entities.extend(
        AdaptiveLightingBinarySensor(bridge, entity_id) for entity_id in bridge.entity_ids
    )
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


def _ts(millis: int) -> str:
    return datetime.fromtimestamp(millis / 1000, tz=UTC).isoformat()


class AdaptiveLightingBinarySensor(AdaptiveHomeKitEntity, BinarySensorEntity):
    """On while Adaptive Lighting (enabled from Apple Home) drives the light."""

    _attr_translation_key = "adaptive_lighting"

    def __init__(self, bridge: Any, entity_id: str) -> None:
        super().__init__(bridge, f"adaptive_{slugify(entity_id)}")
        self.light_entity_id = entity_id
        state: State | None = bridge.hass.states.get(entity_id)
        name = state.name if state else entity_id
        self._attr_translation_placeholders = {"light": name}

    def _caps(self) -> LightCapabilities | None:
        accessory = self.bridge.accessories.get(self.light_entity_id)
        if accessory is not None:
            return accessory.caps
        state = self.hass.states.get(self.light_entity_id)
        if state is None:
            return None
        return detect_capabilities(state, self.bridge.light_settings(self.light_entity_id))

    @property
    def is_on(self) -> bool:
        """Adaptive Lighting active."""
        accessory = self.bridge.accessories.get(self.light_entity_id)
        return bool(accessory and accessory.adaptive_active)

    @property
    def icon(self) -> str:
        """Icon."""
        return "mdi:theme-light-dark" if self.is_on else "mdi:lightbulb-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Capabilities and current adaptive target."""
        caps = self._caps()
        accessory = self.bridge.accessories.get(self.light_entity_id)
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
                attrs["schedule_start"] = _ts(adaptive.transition.transition_start_millis)
                attrs["schedule_end"] = _ts(adaptive.transition.end_millis)
        return attrs
