# SPDX-License-Identifier: GPL-3.0-or-later
"""Diagnostics for Adaptive HomeKit Bridge."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import AdaptiveHomeKitConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AdaptiveHomeKitConfigEntry
) -> dict[str, Any]:
    """Return diagnostics (no pairing keys or setup code)."""
    bridge = entry.runtime_data
    return {
        "entry": {"data": dict(entry.data), "options": dict(entry.options)},
        "bridge": bridge.diagnostics(),
    }
