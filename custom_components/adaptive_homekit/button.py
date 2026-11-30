# SPDX-License-Identifier: GPL-3.0-or-later
"""Button to reset the HomeKit pairing."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import AdaptiveHomeKitConfigEntry
from .entity import AdaptiveHomeKitEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaptiveHomeKitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the button."""
    async_add_entities([ResetPairingButton(entry.runtime_data)])


class ResetPairingButton(AdaptiveHomeKitEntity, ButtonEntity):
    """Forget all paired Apple devices and generate a new setup code."""

    _attr_translation_key = "reset_pairing"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False  # destructive, opt-in

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "reset_pairing")

    async def async_press(self) -> None:
        """Reset."""
        entry = self.bridge.entry
        await self.bridge.async_reset_pairing()
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
