# SPDX-License-Identifier: GPL-3.0-or-later
"""Constants for the Adaptive HomeKit Bridge integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "adaptive_homekit"
NAME: Final = "Adaptive HomeKit Bridge"
MANUFACTURER: Final = "Adaptive HomeKit Bridge"

# Config entry data
CONF_BRIDGE_NAME: Final = "bridge_name"
CONF_PORT: Final = "port"

# Config entry options
CONF_ENTITIES: Final = "entities"
CONF_BRIDGE_ENABLED: Final = "bridge_enabled"
CONF_TRANSITION: Final = "transition"
CONF_MIN_MIRED_DELTA: Final = "min_mired_delta"
CONF_DETECT_EXTERNAL_CHANGES: Final = "detect_external_changes"
CONF_ADVERTISE_IP: Final = "advertise_ip"
CONF_LIGHTS: Final = "lights"  # every per-light setting (configuration 1.4)
CONF_LIGHT_SETTINGS: Final = "light_settings"  # before 1.4 (migration only)
CONF_ADAPTIVE_BRIGHTNESS: Final = "adaptive_brightness"

# HomeKit / Adaptive Lighting settings of a light (options[CONF_LIGHTS][entity_id])
CONF_MIN_KELVIN: Final = "min_kelvin"
CONF_MAX_KELVIN: Final = "max_kelvin"
CONF_TEMPERATURE_OFFSET: Final = "temperature_offset"
CONF_EMULATE_COLOR_TEMP: Final = "emulate_color_temp"
CONF_ADAPTIVE_LIGHTING: Final = "adaptive_lighting"

DEFAULT_BRIDGE_NAME: Final = "Adaptive Lighting Bridge"
# The native HomeKit Bridge starts at 21063/21064; stay clear of its range.
DEFAULT_PORT: Final = 21080
DEFAULT_TRANSITION: Final = 1.0
DEFAULT_MIN_MIRED_DELTA: Final = 2
DEFAULT_DETECT_EXTERNAL_CHANGES: Final = True

# HomeKit limit: a bridge can expose at most 150 accessories (incl. itself).
MAX_BRIDGED_ACCESSORIES: Final = 149

# Time during which a state change is attributed to our own command.
OWN_COMMAND_GRACE_SECONDS: Final = 15.0
# Kelvin tolerance (relative) when comparing reported and requested temperature.
KELVIN_TOLERANCE_RATIO: Final = 0.03
# Absolute mired tolerance used for manual change detection.
MIRED_TOLERANCE: Final = 6
# Hue/saturation tolerance for emulated colour temperature.
HUE_TOLERANCE: Final = 6.0
SATURATION_TOLERANCE: Final = 8.0

STORAGE_VERSION: Final = 1
SAVE_DELAY: Final = 2

SIGNAL_STATE_UPDATED: Final = f"{DOMAIN}_state_updated_{{}}"
SIGNAL_LIGHT_UPDATED: Final = f"{DOMAIN}_light_updated_{{}}_{{}}"
# Global and room entities only (coalesced after per-light changes).
SIGNAL_SUMMARY_UPDATED: Final = f"{DOMAIN}_summary_updated_{{}}"
# Entities whose value moves with time alone (targets, sun): refreshed by each
# Adaptive Brightness cycle, the others only when something happens.
SIGNAL_TICK: Final = f"{DOMAIN}_tick_{{}}"
# Coalescing delay of the summary refresh (seconds).
SUMMARY_REFRESH_DELAY: Final = 1.0

SERVICE_RESET_PAIRING: Final = "reset_pairing"
SERVICE_DISABLE_ADAPTIVE_LIGHTING: Final = "disable_adaptive_lighting"
SERVICE_RESUME_ADAPTIVE_BRIGHTNESS: Final = "resume_adaptive_brightness"
SERVICE_SUSPEND_ADAPTIVE_BRIGHTNESS: Final = "suspend_adaptive_brightness"
ATTR_MINUTES: Final = "minutes"

ATTR_ENTRY_ID: Final = "entry_id"
