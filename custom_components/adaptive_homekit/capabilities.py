# SPDX-License-Identifier: GPL-3.0-or-later
"""Detection of the HomeKit relevant capabilities of a Home Assistant light."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from homeassistant.components.light import (
    ATTR_MAX_COLOR_TEMP_KELVIN,
    ATTR_MIN_COLOR_TEMP_KELVIN,
    ATTR_SUPPORTED_COLOR_MODES,
    ColorMode,
    LightEntityFeature,
    brightness_supported,
    color_temp_supported,
)
from homeassistant.const import ATTR_FRIENDLY_NAME, ATTR_SUPPORTED_FEATURES
from homeassistant.core import State
from homeassistant.util.color import color_temperature_kelvin_to_mired

from .const import (
    CONF_ADAPTIVE_LIGHTING,
    CONF_EMULATE_COLOR_TEMP,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    CONF_TEMPERATURE_OFFSET,
)

COLOR_MODES_WITH_HS = {
    ColorMode.HS,
    ColorMode.RGB,
    ColorMode.RGBW,
    ColorMode.RGBWW,
    ColorMode.XY,
}

# Defaults used by Home Assistant when a light does not report its range.
DEFAULT_MIN_KELVIN = 2000
DEFAULT_MAX_KELVIN = 6535
# Range used when colour temperature is emulated on RGB-only lights.
EMULATED_MIN_KELVIN = 2000
EMULATED_MAX_KELVIN = 6500
# Bounds accepted by HomeKit for the ColorTemperature characteristic (mired).
HOMEKIT_MIN_MIRED = 50
HOMEKIT_MAX_MIRED = 1000


class AdaptiveLightingSupport(StrEnum):
    """How Adaptive Lighting can be offered for a light."""

    NATIVE = "native"  # brightness + colour temperature
    EMULATED = "emulated"  # brightness + colour, temperature emulated via HS
    UNSUPPORTED = "unsupported"
    DISABLED = "disabled"  # supported but turned off by the user


@dataclass(slots=True)
class LightCapabilities:
    """Snapshot of what a light can do, as seen by HomeKit."""

    entity_id: str
    name: str
    supported_color_modes: list[str] = field(default_factory=list)
    supports_brightness: bool = False
    supports_color_temp: bool = False
    supports_color: bool = False
    supports_transition: bool = False
    device_min_kelvin: int = DEFAULT_MIN_KELVIN
    device_max_kelvin: int = DEFAULT_MAX_KELVIN
    # user settings
    emulate_color_temp: bool = False
    adaptive_lighting_enabled: bool = True
    min_kelvin_override: int | None = None
    max_kelvin_override: int | None = None
    temperature_offset: int = 0

    # ------------------------------------------------------------ derived

    @property
    def exposes_color_temp(self) -> bool:
        """Whether a ColorTemperature characteristic is exposed."""
        return self.supports_color_temp or (self.emulate_color_temp and self.supports_color)

    @property
    def emulated(self) -> bool:
        """Colour temperature is emulated through hue/saturation."""
        return not self.supports_color_temp and self.exposes_color_temp

    @property
    def adaptive_lighting(self) -> AdaptiveLightingSupport:
        """Adaptive Lighting support level."""
        if not self.supports_brightness or not self.exposes_color_temp:
            return AdaptiveLightingSupport.UNSUPPORTED
        if not self.adaptive_lighting_enabled:
            return AdaptiveLightingSupport.DISABLED
        if self.emulated:
            return AdaptiveLightingSupport.EMULATED
        return AdaptiveLightingSupport.NATIVE

    @property
    def offers_adaptive_lighting(self) -> bool:
        """Expose the Adaptive Lighting characteristics to HomeKit."""
        return self.adaptive_lighting in (
            AdaptiveLightingSupport.NATIVE,
            AdaptiveLightingSupport.EMULATED,
        )

    @property
    def unsupported_reason(self) -> str | None:
        """Human readable reason why Adaptive Lighting is not available."""
        if not self.supports_brightness:
            return "no brightness control"
        if not self.exposes_color_temp:
            if self.supports_color:
                return "no colour temperature (enable emulation to use RGB)"
            return "no colour temperature control"
        if not self.adaptive_lighting_enabled:
            return "disabled in the integration options"
        return None

    @property
    def min_kelvin(self) -> int:
        """Effective minimum colour temperature (warmest)."""
        base = EMULATED_MIN_KELVIN if self.emulated else self.device_min_kelvin
        if self.min_kelvin_override:
            base = max(base, self.min_kelvin_override)
        return base

    @property
    def max_kelvin(self) -> int:
        """Effective maximum colour temperature (coolest)."""
        base = EMULATED_MAX_KELVIN if self.emulated else self.device_max_kelvin
        if self.max_kelvin_override:
            base = min(base, self.max_kelvin_override)
        return max(base, self.min_kelvin)

    @property
    def min_mired(self) -> int:
        """Minimum mired value for the HomeKit characteristic."""
        mired = color_temperature_kelvin_to_mired(self.max_kelvin)
        return max(HOMEKIT_MIN_MIRED, min(HOMEKIT_MAX_MIRED, mired))

    @property
    def max_mired(self) -> int:
        """Maximum mired value for the HomeKit characteristic."""
        mired = color_temperature_kelvin_to_mired(self.min_kelvin)
        return max(self.min_mired, min(HOMEKIT_MAX_MIRED, mired))

    @property
    def structure_key(self) -> tuple[Any, ...]:
        """Changes of this key require rebuilding the HomeKit accessory."""
        return (
            self.supports_brightness,
            self.exposes_color_temp,
            self.supports_color,
            self.offers_adaptive_lighting,
            self.min_mired,
            self.max_mired,
        )

    def as_dict(self) -> dict[str, Any]:
        """Serialize (for caching and diagnostics)."""
        data = asdict(self)
        data["adaptive_lighting"] = self.adaptive_lighting.value
        data["min_mired"] = self.min_mired
        data["max_mired"] = self.max_mired
        data["unsupported_reason"] = self.unsupported_reason
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LightCapabilities:
        """Restore from :meth:`as_dict` output."""
        names = set(cls.__dataclass_fields__)
        return cls(**{key: value for key, value in data.items() if key in names})

    def summary(self) -> str:
        """Short summary used in the configuration UI."""
        features = []
        if self.supports_brightness:
            features.append("brightness")
        if self.supports_color_temp:
            features.append(f"white {self.device_min_kelvin}-{self.device_max_kelvin}K")
        if self.supports_color:
            features.append("colour")
        al = self.adaptive_lighting
        if al == AdaptiveLightingSupport.NATIVE:
            status = "Adaptive Lighting ✅"
        elif al == AdaptiveLightingSupport.EMULATED:
            status = "Adaptive Lighting ✅ (emulated via RGB)"
        else:
            status = f"Adaptive Lighting ❌ ({self.unsupported_reason})"
        return f"{', '.join(features) or 'on/off only'} — {status}"


def apply_settings(caps: LightCapabilities, settings: dict[str, Any] | None) -> None:
    """Apply the per-light user settings to ``caps``."""
    settings = settings or {}
    caps.emulate_color_temp = bool(settings.get(CONF_EMULATE_COLOR_TEMP, False))
    caps.adaptive_lighting_enabled = bool(settings.get(CONF_ADAPTIVE_LIGHTING, True))
    caps.min_kelvin_override = settings.get(CONF_MIN_KELVIN) or None
    caps.max_kelvin_override = settings.get(CONF_MAX_KELVIN) or None
    caps.temperature_offset = int(settings.get(CONF_TEMPERATURE_OFFSET, 0) or 0)


def detect_capabilities(state: State, settings: dict[str, Any] | None = None) -> LightCapabilities:
    """Build :class:`LightCapabilities` from a light state."""
    attributes = state.attributes
    modes = {ColorMode(mode) for mode in attributes.get(ATTR_SUPPORTED_COLOR_MODES) or []}
    features = attributes.get(ATTR_SUPPORTED_FEATURES, 0) or 0
    caps = LightCapabilities(
        entity_id=state.entity_id,
        name=attributes.get(ATTR_FRIENDLY_NAME) or state.entity_id,
        supported_color_modes=sorted(mode.value for mode in modes),
        supports_brightness=brightness_supported(modes),
        supports_color_temp=color_temp_supported(modes),
        supports_color=bool(modes & COLOR_MODES_WITH_HS),
        supports_transition=bool(features & LightEntityFeature.TRANSITION),
        device_min_kelvin=int(attributes.get(ATTR_MIN_COLOR_TEMP_KELVIN) or DEFAULT_MIN_KELVIN),
        device_max_kelvin=int(attributes.get(ATTR_MAX_COLOR_TEMP_KELVIN) or DEFAULT_MAX_KELVIN),
    )
    if caps.device_max_kelvin < caps.device_min_kelvin:
        caps.device_min_kelvin, caps.device_max_kelvin = (
            caps.device_max_kelvin,
            caps.device_min_kelvin,
        )
    apply_settings(caps, settings)
    return caps
