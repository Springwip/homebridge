# SPDX-License-Identifier: GPL-3.0-or-later
"""Home Assistant helpers shared by the bridge, the device library and the config flow."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.core import HomeAssistant, split_entity_id
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.target import TargetSelection, async_extract_referenced_entity_ids

from .capabilities import LightCapabilities, detect_capabilities

NATIVE_HOMEKIT_DOMAIN = "homekit"


def native_homekit_conflicts(hass: HomeAssistant, entity_ids: list[str]) -> dict[str, str]:
    """Lights that are (probably) also exposed by the built-in HomeKit Bridge.

    Exposing the same light twice creates duplicate accessories in Apple Home.
    The filter of the native integration is evaluated on a best effort basis
    (globs are ignored).
    """
    conflicts: dict[str, str] = {}
    for entry in hass.config_entries.async_entries(NATIVE_HOMEKIT_DOMAIN):
        if entry.disabled_by is not None:
            continue
        options: dict[str, Any] = dict(entry.options)
        filt: dict[str, Any] = options.get("filter") or {}
        include_domains = set(filt.get("include_domains") or [])
        include_entities = set(filt.get("include_entities") or [])
        exclude_domains = set(filt.get("exclude_domains") or [])
        exclude_entities = set(filt.get("exclude_entities") or [])
        for entity_id in entity_ids:
            domain = split_entity_id(entity_id)[0]
            if entity_id in exclude_entities:
                continue
            if include_entities or include_domains:
                exposed = entity_id in include_entities or domain in include_domains
            else:
                exposed = domain not in exclude_domains
            if exposed:
                conflicts[entity_id] = entry.title
    return conflicts


def all_light_capabilities(
    hass: HomeAssistant, light_settings: dict[str, dict[str, Any]] | None = None
) -> dict[str, LightCapabilities]:
    """Capabilities of every light currently known to Home Assistant."""
    light_settings = light_settings or {}
    return {
        state.entity_id: detect_capabilities(state, light_settings.get(state.entity_id))
        for state in hass.states.async_all(LIGHT_DOMAIN)
    }


def capabilities_table(
    hass: HomeAssistant,
    entity_ids: list[str],
    light_settings: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Markdown overview of the selected lights."""
    if not entity_ids:
        return "_No light selected._"
    caps = all_light_capabilities(hass, light_settings)
    conflicts = native_homekit_conflicts(hass, entity_ids)
    lines = []
    for entity_id in entity_ids:
        cap = caps.get(entity_id)
        if cap is None:
            lines.append(f"- **{entity_id}**: not available right now")
            continue
        line = f"- **{cap.name}** (`{entity_id}`): {cap.summary()}"
        if entity_id in conflicts:
            line += f" ⚠️ also exposed by HomeKit Bridge “{conflicts[entity_id]}”"
        lines.append(line)
    return "\n".join(lines)


_INVALID_NAME_CHARS = re.compile(r"[^\w '\-.,#&]+", re.UNICODE)
_EDGE = re.compile(r"^[^0-9A-Za-zÀ-ÿ]+|[^0-9A-Za-zÀ-ÿ]+$")


def homekit_safe_name(name: str, fallback: str = "Light") -> str:
    """Make a name acceptable for iOS (it rejects some characters / edges)."""
    cleaned = _INVALID_NAME_CHARS.sub(" ", name)
    cleaned = _EDGE.sub("", re.sub(r"\s+", " ", cleaned)).strip()
    return cleaned[:64] or fallback


def referenced_entities(hass: HomeAssistant, data: dict[str, Any]) -> set[str]:
    """Entities targeted by service data (entity, device, area, floor, label)."""
    selected = async_extract_referenced_entity_ids(hass, TargetSelection(data))
    return selected.referenced | selected.indirectly_referenced


def main_device(hass: HomeAssistant, device_id: str | None) -> dr.DeviceEntry | None:
    """The device that describes the hardware of an entity.

    An entity can belong to a *child device* (a logical part of a device),
    which has no manufacturer / model of its own: those are read from its
    parent device.
    """
    if not device_id:
        return None
    registry = dr.async_get(hass)
    device = registry.async_get(device_id)
    if isinstance(device, dr.ChildDeviceEntry):
        parent = registry.async_get(device.parent_device_id, include_child_devices=False)
        return parent if isinstance(parent, dr.DeviceEntry) else None
    return device
