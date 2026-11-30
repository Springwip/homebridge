"""Sensors: global, room, per light and diagnostic."""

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
from .entity import AdaptiveHomeKitEntity, LightEntity, room_device_info

SCAN_INTERVAL = timedelta(seconds=60)

STATUS_OPTIONS = ["running", "waiting_for_pairing", "stopped", "disabled"]
ROOM_OPTIONS = ["active", "partial", "suspended", "inactive"]
SYNC_OPTIONS = [
    "in_sync",
    "adjusting",
    "suspended",
    "off",
    "not_controlled",
    "unavailable",
    "error",
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AdaptiveHomeKitConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""
    bridge = entry.runtime_data
    entities: list[SensorEntity] = [
        BridgeStatusSensor(bridge),
        ConnectedControllersSensor(bridge),
        AdaptiveCountSensor(bridge),
        BrightnessControlledSensor(bridge),
        BrightnessSuspendedSensor(bridge),
    ]
    for area_id in bridge.exposed_rooms():
        entities += [RoomStateSensor(bridge, area_id), RoomTargetSensor(bridge, area_id)]
    for entity_id in bridge.entity_ids:
        # Kept for every light as before (unavailable without brightness support).
        entities += [
            AdaptiveBrightnessSensor(bridge, entity_id),
            ModelSensor(bridge, entity_id),
            SyncSensor(bridge, entity_id),
        ]
    async_add_entities(entities)


# ---------------------------------------------------------------- global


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
    _attr_entity_registry_enabled_default = False
    _attr_should_poll = True  # cheap in-memory read, once a minute

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "connected_controllers")

    @property
    def native_value(self) -> int:
        """Connections."""
        return self.bridge.connected_controllers


class AdaptiveCountSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Lights currently driven by Adaptive Lighting."""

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
        compatible = sorted(e for e, a in self.bridge.accessories.items() if a.adaptive is not None)
        return {"compatible": len(compatible), "compatible_lights": compatible}


def _controllers(bridge: Any) -> list[Any]:
    return [a.brightness for a in bridge.accessories.values() if a.brightness]


class BrightnessControlledSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Lights whose brightness is currently managed automatically."""

    _attr_translation_key = "brightness_controlled"

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "brightness_controlled")

    @property
    def native_value(self) -> int:
        """Lights under automatic control (enabled and not suspended)."""
        return sum(1 for c in _controllers(self.bridge) if c.controlling)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Compatible / suspended lights."""
        controllers = _controllers(self.bridge)
        sun = self.bridge.brightness_conditions().sun
        return {
            "sun_elevation": sun.elevation if sun else None,
            "sun_azimuth": sun.azimuth if sun else None,
            "sun_source": sun.source if sun else "unavailable",
            "enabled": self.bridge.brightness_enabled,
            "compatible": len(controllers),
            "suspended": sorted(c.entity_id for c in controllers if c.active and c.suspended),
        }


class BrightnessSuspendedSensor(AdaptiveHomeKitEntity, SensorEntity):
    """Lights suspended after a manual change."""

    _attr_translation_key = "brightness_suspended"

    def __init__(self, bridge: Any) -> None:
        super().__init__(bridge, "brightness_suspended")

    def _suspended(self) -> list[str]:
        return sorted(c.entity_id for c in _controllers(self.bridge) if c.active and c.suspended)

    @property
    def native_value(self) -> int:
        """Count."""
        return len(self._suspended())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Which lights."""
        return {"lights": self._suspended()}


# ------------------------------------------------------------------ rooms


class _RoomEntity(AdaptiveHomeKitEntity):
    def __init__(self, bridge: Any, key: str, area_id: str, object_id: str) -> None:
        info = room_device_info(bridge, area_id)
        super().__init__(bridge, f"{key}_{area_id}", info)
        self.area_id = area_id
        # Explicit entity id for new rooms: the device is named after the area,
        # and recent Home Assistant versions also prefix entity ids with the area
        # ("sensor.living_room_living_room_…" otherwise).
        self.entity_id = f"sensor.{slugify(str(info.get('name') or area_id))}_{object_id}"

    def _status(self) -> dict[str, Any]:
        return self.bridge.room_status(self.area_id)


class RoomStateSensor(_RoomEntity, SensorEntity):
    """Adaptive state of a room: active / partial / suspended / inactive."""

    _attr_translation_key = "room_state"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ROOM_OPTIONS

    def __init__(self, bridge: Any, area_id: str) -> None:
        super().__init__(bridge, "room_state", area_id, "adaptive_lighting")

    @property
    def native_value(self) -> str:
        """State."""
        return self._status()["state"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Lights and counts."""
        status = self._status()
        return {
            "lights": status["lights"],
            "lights_count": len(status["lights"]),
            "compatible": len(status["compatible"]),
            "adaptive_lighting": len(status["adaptive_lighting"]),
            "adaptive_brightness": len(status["adaptive_brightness"]),
            "suspended": status["suspended"],
            "profile": status["profile"],
        }


class RoomTargetSensor(_RoomEntity, SensorEntity):
    """Target brightness of the room's profile (before per-light factors)."""

    _attr_translation_key = "room_target"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, bridge: Any, area_id: str) -> None:
        super().__init__(bridge, "room_target", area_id, "target_brightness")

    @property
    def native_value(self) -> int:
        """Target."""
        return self._status()["target"]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Profile and limits."""
        status = self._status()
        return {
            "profile": status["profile"],
            "min_brightness": status["min_brightness"],
            "max_brightness": status["max_brightness"],
            "adaptive_brightness_enabled": self.bridge.brightness_enabled,
            "source": status["source"],
            "sun_elevation": status["sun_elevation"],
            "daylight": status["daylight"],
            "night_weight": status["night_weight"],
        }


# ----------------------------------------------------------------- lights


class AdaptiveBrightnessSensor(LightEntity, SensorEntity):
    """Target brightness of one light, with its profile and suspension state."""

    _attr_translation_key = "light_target_brightness"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, bridge: Any, entity_id: str) -> None:
        # Unique id unchanged since 0.4 (entity id, history and automations kept).
        super().__init__(bridge, f"brightness_{slugify(entity_id)}", entity_id)

    def _controller(self) -> Any:
        accessory = self.accessory
        return accessory.brightness if accessory else None

    @property
    def available(self) -> bool:
        """Only once the light's brightness controller exists."""
        return self._controller() is not None

    @property
    def native_value(self) -> int | None:
        """Target brightness right now."""
        controller = self._controller()
        return None if controller is None else controller.target_pct()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Profile level, room, function, setting sources, suspension, hardware."""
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


class ModelSensor(LightEntity, SensorEntity):
    """Identified hardware model (diagnostic)."""

    _attr_translation_key = "light_model"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, bridge: Any, entity_id: str) -> None:
        super().__init__(bridge, f"model_{slugify(entity_id)}", entity_id)

    @property
    def native_value(self) -> str:
        """Model name, or the identification status."""
        library = get_library(self.hass)
        if library is None:
            return "unknown"
        info = library.hardware(self.light_entity_id)
        return (info.model.name if info.model else info.match.status.value)[:250]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Manufacturer and key characteristics with their confidence."""
        library = get_library(self.hass)
        if library is None:
            return {}
        info = library.hardware(self.light_entity_id)
        return {
            "manufacturer": info.identity.manufacturer,
            "model_reported": info.identity.model,
            "model_id": info.identity.model_id,
            "firmware": info.identity.sw_version,
            "identification": info.match.status.value,
            "model_choice": info.model_source,
            "validated": info.validated,
            "lumens": info.profile.lumens,
            "lumens_confidence": info.profile.confidence("lumens").value,
            "watts": info.profile.get("watts"),
        }


class SyncSensor(LightEntity, SensorEntity):
    """Synchronisation with the adaptive targets, last command, errors."""

    _attr_translation_key = "light_sync"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SYNC_OPTIONS
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, bridge: Any, entity_id: str) -> None:
        super().__init__(bridge, f"sync_{slugify(entity_id)}", entity_id)

    @property
    def available(self) -> bool:
        """Once the bridge runs."""
        return self.accessory is not None

    @property
    def native_value(self) -> str | None:
        """State."""
        accessory = self.accessory
        return None if accessory is None else accessory.sync_state()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Last command and last error."""
        accessory = self.accessory
        if accessory is None:
            return {}
        return {
            "last_command": accessory.last_command,
            "last_command_at": (
                accessory.last_command_at.isoformat() if accessory.last_command_at else None
            ),
            "last_error": accessory.last_error,
            "last_error_at": (
                accessory.last_error_at.isoformat() if accessory.last_error_at else None
            ),
        }
