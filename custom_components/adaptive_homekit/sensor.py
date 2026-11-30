"""Sensors: bridge status and connected HomeKit controllers."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import AdaptiveHomeKitConfigEntry
from .device_library import get_library
from .entity import AdaptiveHomeKitEntity

SCAN_INTERVAL = timedelta(seconds=60)

STATUS_OPTIONS = ["running", "waiting_for_pairing", "stopped", "disabled"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaptiveHomeKitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    bridge = entry.runtime_data
    async_add_entities(
        [
            BridgeStatusSensor(bridge),
            ConnectedControllersSensor(bridge),
            AdaptiveCountSensor(bridge),
            BrightnessControlledSensor(bridge),
            *(AdaptiveBrightnessSensor(bridge, entity_id) for entity_id in bridge.entity_ids),
        ]
    )


class BridgeStatusSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Overall state of the bridge."""

    _attr_translation_key = "status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUS_OPTIONS

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "status")

    @property
    def native_value(self) -> str:
        """Status."""
        if not self.bridge.enabled:
            return "disabled"
        if not self.bridge.running:
            return "stopped"
        return "running" if self.bridge.paired else "waiting_for_pairing"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Exposed lights."""
        return {
            "exposed_lights": sorted(self.bridge.accessories),
            "missing_lights": [
                e for e in self.bridge.entity_ids if e not in self.bridge.accessories
            ],
            "port": self.bridge.port,
        }


class ConnectedControllersSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Open HAP connections (iPhones, iPads, home hubs...)."""

    _attr_translation_key = "connected_controllers"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = True  # cheap in-memory read, once a minute

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "connected_controllers")

    @property
    def native_value(self) -> int:
        """Connections."""
        return self.bridge.connected_controllers


class AdaptiveCountSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Number of lights currently driven by Adaptive Lighting."""

    _attr_translation_key = "adaptive_count"

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "adaptive_count")

    @property
    def native_value(self) -> int:
        """Count."""
        return sum(1 for acc in self.bridge.accessories.values() if acc.adaptive_active)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Compatible lights."""
        return {
            "compatible_lights": sorted(
                e for e, acc in self.bridge.accessories.items() if acc.adaptive is not None
            )
        }


class BrightnessControlledSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Number of lights whose brightness is currently managed automatically."""

    _attr_translation_key = "brightness_controlled"

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "brightness_controlled")

    def _controllers(self) -> list[Any]:
        return [a.brightness for a in self.bridge.accessories.values() if a.brightness]

    @property
    def native_value(self) -> int:
        """Lights under automatic control (enabled and not suspended)."""
        return sum(1 for c in self._controllers() if c.controlling)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Compatible / suspended lights."""
        controllers = self._controllers()
        return {
            "enabled": self.bridge.brightness_enabled,
            "compatible": len(controllers),
            "suspended": sorted(c.entity_id for c in controllers if c.active and c.suspended),
        }


class AdaptiveBrightnessSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Target brightness of one light, with its profile and suspension state."""

    _attr_translation_key = "adaptive_brightness"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, bridge: Any, entity_id: str) -> None:
        super().__init__(bridge, f"brightness_{slugify(entity_id)}")
        self.light_entity_id = entity_id
        state = bridge.hass.states.get(entity_id)
        self._attr_translation_placeholders = {"light": state.name if state else entity_id}

    def _controller(self) -> Any:
        accessory = self.bridge.accessories.get(self.light_entity_id)
        return accessory.brightness if accessory else None

    @property
    def available(self) -> bool:
        """Only for lights with brightness control."""
        return self._controller() is not None

    @property
    def native_value(self) -> int | None:
        """Target brightness right now."""
        controller = self._controller()
        return None if controller is None else controller.target_pct()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Profile level, room, sources, suspension."""
        controller = self._controller()
        if controller is None:
            return {"light": self.light_entity_id}
        status = controller.status()
        status.pop("curve", None)
        attrs = {"light": self.light_entity_id, **status}
        library = get_library(self.hass)
        if library is not None:
            info = library.hardware(self.light_entity_id)
            attrs["hardware"] = {
                "manufacturer": info.identity.manufacturer,
                "model": info.model.name if info.model else None,
                "identification": info.match.status.value,
                "model_choice": info.model_source,
                "validated": info.validated,
                "lumens": info.profile.lumens,
                "lumens_confidence": info.profile.confidence("lumens").value,
                "watts": info.profile.get("watts"),
            }
        return attrs
