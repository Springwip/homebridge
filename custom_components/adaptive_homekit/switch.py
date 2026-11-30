# SPDX-License-Identifier: GPL-3.0-or-later
"""Switches: HomeKit bridge, Adaptive Brightness (global and per light)."""

from __future__ import annotations

import copy
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import slugify

from . import AdaptiveHomeKitConfigEntry
from .brightness_profiles import C_ENABLED, C_LIGHTS, F_ENABLED
from .const import CONF_BRIDGE_ENABLED
from .entity import AdaptiveHomeKitEntity, LightEntity
from .options import brightness_config, with_brightness_config


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaptiveHomeKitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches."""
    bridge = entry.runtime_data
    entities: list[SwitchEntity] = [BridgeEnabledSwitch(bridge), AdaptiveBrightnessSwitch(bridge)]
    for entity_id in bridge.entity_ids:
        caps = bridge.light_capabilities(entity_id)
        if caps is None or caps.supports_brightness:
            entities.append(LightAdaptiveBrightnessSwitch(bridge, entity_id))
    async_add_entities(entities)


def _update_brightness_config(entity: AdaptiveHomeKitEntity, change: Any) -> None:
    """Apply a change to the Adaptive Brightness options (live, no restart)."""
    entry = entity.bridge.entry
    config = copy.deepcopy(brightness_config(entry.options))
    change(config)
    entity.hass.config_entries.async_update_entry(
        entry, options=with_brightness_config(entry.options, config)
    )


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


class AdaptiveBrightnessSwitch(AdaptiveHomeKitEntity, SwitchEntity):
    """Master switch of Adaptive Brightness (applied live, no restart)."""

    _attr_translation_key = "adaptive_brightness"

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "adaptive_brightness")

    @property
    def is_on(self) -> bool:
        """Enabled."""
        return self.bridge.brightness_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable Adaptive Brightness."""
        _update_brightness_config(self, lambda c: c.__setitem__(C_ENABLED, True))

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable Adaptive Brightness."""
        _update_brightness_config(self, lambda c: c.__setitem__(C_ENABLED, False))


class LightAdaptiveBrightnessSwitch(LightEntity, SwitchEntity):
    """Adaptive Brightness for one light (its individual profile)."""

    _attr_translation_key = "light_adaptive_brightness"

    def __init__(self, bridge: Any, entity_id: str) -> None:
        super().__init__(bridge, f"light_ab_{slugify(entity_id)}", entity_id)

    @property
    def is_on(self) -> bool:
        """Enabled for this light (by its profile)."""
        return bool(self.bridge.brightness_profile(self.light_entity_id)[F_ENABLED])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Master switch and where the setting comes from."""
        profile = self.bridge.brightness_profile(self.light_entity_id)
        return {
            "adaptive_brightness_enabled": self.bridge.brightness_enabled,
            "setting_from": profile.sources[F_ENABLED],
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable: inherit when the parent profile enables it, else force it."""
        self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable for this light only."""
        self._set(False)

    def _set(self, enabled: bool) -> None:
        entity_id = self.light_entity_id

        def change(config: dict[str, Any]) -> None:
            lights = config.setdefault(C_LIGHTS, {})
            light = dict(lights.get(entity_id) or {})
            light.pop(F_ENABLED, None)
            lights[entity_id] = light
            inherited = self.bridge_profile_without_light(config)
            if enabled != inherited:
                light[F_ENABLED] = enabled
            if light:
                lights[entity_id] = light
            else:
                lights.pop(entity_id, None)

        _update_brightness_config(self, change)

    def bridge_profile_without_light(self, config: dict[str, Any]) -> bool:
        """Value the light would inherit from its function / room / global."""
        from .brightness_profiles import resolve_profile  # noqa: PLC0415

        area_id = self.bridge.light_area(self.light_entity_id)[0]
        return bool(resolve_profile(config, self.light_entity_id, area_id)[F_ENABLED])
