"""Compatibility with several Home Assistant releases."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.const import SERVICE_TURN_ON
from homeassistant.core import HomeAssistant, ServiceCall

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
    from homeassistant.helpers.service import (
        async_extract_referenced_entity_ids as _legacy_extract,
    )

    def referenced_entities(hass: HomeAssistant, data: dict[str, Any]) -> set[str]:
        """Entities targeted by service data (entity, device, area, floor, label)."""
        call = ServiceCall(hass, LIGHT_DOMAIN, SERVICE_TURN_ON, data)
        selected = _legacy_extract(hass, call)
        return selected.referenced | selected.indirectly_referenced
