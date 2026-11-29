"""Base entity for Adaptive HomeKit Bridge."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .bridge import AdaptiveHomeKitBridge
from .const import DOMAIN, MANUFACTURER, SIGNAL_STATE_UPDATED


class AdaptiveHomeKitEntity(Entity):
    """Entity attached to the bridge device and refreshed on bridge events."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, bridge: AdaptiveHomeKitBridge, key: str) -> None:
        self.bridge = bridge
        self._attr_unique_id = f"{bridge.entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, bridge.entry_id)},
            name=bridge.name,
            manufacturer=MANUFACTURER,
            model="HomeKit bridge with Adaptive Lighting",
            sw_version=bridge.version,
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to bridge updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_STATE_UPDATED.format(self.bridge.entry_id),
                self.async_write_ha_state,
            )
        )
