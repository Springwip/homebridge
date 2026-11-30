"""Compatibility with several Home Assistant releases (2026.2 → current)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.const import SERVICE_TURN_ON
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry as dr

try:  # target helpers (async_extract_referenced_entity_ids left helpers.service in 2026)
    from homeassistant.helpers.target import (
        TargetSelection,
        async_extract_referenced_entity_ids as _extract_targets,
    )

    def referenced_entities(hass: HomeAssistant, data: dict[str, Any]) -> set[str]:
        """Entities targeted by service data (entity, device, area, floor, label)."""
        selected = _extract_targets(hass, TargetSelection(data))
        return selected.referenced | selected.indirectly_referenced

except ImportError:  # older releases
    from homeassistant.helpers.service import (  # type: ignore[attr-defined]
        async_extract_referenced_entity_ids as _legacy_extract,
    )

    def referenced_entities(hass: HomeAssistant, data: dict[str, Any]) -> set[str]:
        """Entities targeted by service data (entity, device, area, floor, label)."""
        call = ServiceCall(hass, LIGHT_DOMAIN, SERVICE_TURN_ON, data)
        selected = _legacy_extract(hass, call)
        return selected.referenced | selected.indirectly_referenced


def main_device(hass: HomeAssistant, device_id: str | None) -> Any | None:
    """The device that describes the hardware of an entity.

    Since Home Assistant 2026.10 an entity can belong to a *child device* (a
    logical part of a device) which has no manufacturer / model of its own:
    those are read from its parent.
    """
    if not device_id:
        return None
    registry = dr.async_get(hass)
    device: Any = registry.async_get(device_id)
    parent_id = getattr(device, "parent_device_id", None) if device is not None else None
    if parent_id:
        return registry.async_get(parent_id) or device
    return device
