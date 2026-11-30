# SPDX-License-Identifier: GPL-3.0-or-later
"""Entities of Adaptive HomeKit Bridge and where they live.

Organisation (Home Assistant devices):

* **bridge device** — global level: status, counters, master switches,
  pairing (diagnostic / configuration);
* **one device per room** (Home Assistant area with exposed lights, placed in
  that area) — room level: adaptive state, target brightness;
* **the light's own device** (created by Hue, ZHA, Govee…, linked through
  ``Entity.device_entry`` and left untouched) — individual level: Adaptive Brightness switch, Adaptive Lighting, target brightness,
  manual suspension, plus diagnostic entities (disabled by default). A light
  without a device gets a small device of its own, under the bridge.

Unique ids of the entities that existed before this organisation are kept, so
their entity ids, history, statistics and automations are preserved.
"""

from __future__ import annotations

from typing import Any

from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify

from .bridge import AdaptiveHomeKitBridge
from .const import (
    DOMAIN,
    MANUFACTURER,
    SIGNAL_LIGHT_UPDATED,
    SIGNAL_STATE_UPDATED,
    SIGNAL_SUMMARY_UPDATED,
    SIGNAL_TICK,
)


def bridge_device_info(bridge: AdaptiveHomeKitBridge) -> DeviceInfo:
    """The bridge itself (global level)."""
    return DeviceInfo(
        identifiers={(DOMAIN, bridge.entry_id)},
        name=bridge.name,
        manufacturer=MANUFACTURER,
        model="HomeKit bridge with Adaptive Lighting",
        sw_version=bridge.version,
    )


def _via_bridge(bridge: AdaptiveHomeKitBridge) -> DeviceInfo:
    """Link to the bridge device (registered before the platforms)."""
    return DeviceInfo(via_device_id=bridge.device_id) if bridge.device_id else DeviceInfo()


def room_device_info(bridge: AdaptiveHomeKitBridge, area_id: str) -> DeviceInfo:
    """A room (Home Assistant area), placed in that area."""
    area = ar.async_get(bridge.hass).async_get_area(area_id)
    name = area.name if area else area_id
    return DeviceInfo(
        identifiers={(DOMAIN, f"{bridge.entry_id}_area_{area_id}")},
        name=name,
        manufacturer=MANUFACTURER,
        model="Room",
        suggested_area=name,
        entry_type=DeviceEntryType.SERVICE,
        **_via_bridge(bridge),
    )


def light_source_device(bridge: AdaptiveHomeKitBridge, entity_id: str) -> dr.AnyDeviceEntry | None:
    """The device the light already belongs to (Hue, ZHA, Govee…, or a child device)."""
    hass = bridge.hass
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None or not entry.device_id:
        return None
    return dr.async_get(hass).async_get(entry.device_id)


def light_device_info(bridge: AdaptiveHomeKitBridge, entity_id: str) -> DeviceInfo:
    """A small device of its own for a light that has none, under the bridge."""
    hass = bridge.hass
    state = hass.states.get(entity_id)
    area_id, _source = bridge.light_area(entity_id)
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{bridge.entry_id}_light_{slugify(entity_id)}")},
        name=state.name if state else entity_id.split(".", 1)[-1].replace("_", " ").title(),
        manufacturer=MANUFACTURER,
        model="Light",
        **_via_bridge(bridge),
    )
    if area is not None:
        info["suggested_area"] = area.name
    return info


class AdaptiveHomeKitEntity(Entity):
    """Base entity, refreshed on bridge events (no polling).

    Global and room entities also follow the coalesced summary signal; light
    entities follow their own light's signal instead (see ``LightEntity``).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _summary = True
    # The value moves with time alone (target, sun): refreshed by each cycle.
    _time_dependent = False

    def __init__(
        self, bridge: AdaptiveHomeKitBridge, key: str, device_info: DeviceInfo | None = None
    ) -> None:
        self.bridge = bridge
        self._attr_unique_id = f"{bridge.entry_id}_{key}"
        self._attr_device_info = device_info or bridge_device_info(bridge)

    async def async_added_to_hass(self) -> None:
        """Subscribe to bridge updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_STATE_UPDATED.format(self.bridge.entry_id),
                self.async_write_ha_state,
            )
        )
        if self._time_dependent:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass, SIGNAL_TICK.format(self.bridge.entry_id), self.async_write_ha_state
                )
            )
        if self._summary:
            self.async_on_remove(
                async_dispatcher_connect(
                    self.hass,
                    SIGNAL_SUMMARY_UPDATED.format(self.bridge.entry_id),
                    self.async_write_ha_state,
                )
            )


class LightEntity(AdaptiveHomeKitEntity):
    """Entity of one exposed light (lives on the light's device)."""

    _summary = False

    def __init__(self, bridge: AdaptiveHomeKitBridge, key: str, entity_id: str) -> None:
        source = light_source_device(bridge, entity_id)
        if source is not None:
            # Attach to the existing device without touching it (the mechanism
            # Home Assistant's own helpers use to link to a source device).
            super().__init__(bridge, key)
            self._attr_device_info = None
            self.device_entry = source
        else:
            super().__init__(bridge, key, light_device_info(bridge, entity_id))
        self.light_entity_id = entity_id

    @property
    def accessory(self) -> Any:
        """The HomeKit accessory of the light (None until the bridge runs)."""
        return self.bridge.accessories.get(self.light_entity_id)

    async def async_added_to_hass(self) -> None:
        """Also refresh on this light's own updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_LIGHT_UPDATED.format(self.bridge.entry_id, self.light_entity_id),
                self.async_write_ha_state,
            )
        )
