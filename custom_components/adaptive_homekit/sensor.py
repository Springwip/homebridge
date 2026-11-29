"""Sensors: bridge status and connected HomeKit controllers."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AdaptiveHomeKitConfigEntry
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
