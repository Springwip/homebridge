"""Switch to enable / disable the bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AdaptiveHomeKitConfigEntry
from .const import CONF_BRIDGE_ENABLED
from .entity import AdaptiveHomeKitEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaptiveHomeKitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switch."""
    async_add_entities([BridgeEnabledSwitch(entry.runtime_data)])


class BridgeEnabledSwitch(AdaptiveHomeKitEntity, SwitchEntity):
    """Starts / stops the HomeKit bridge (persisted in the options)."""

    _attr_translation_key = "bridge_enabled"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "bridge_enabled")

    @property
    def is_on(self) -> bool:
        """Enabled."""
        return self.bridge.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the bridge."""
        self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the bridge."""
        self._set(False)

    def _set(self, enabled: bool) -> None:
        entry = self.bridge.entry
        self.hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_BRIDGE_ENABLED: enabled}
        )
