# SPDX-License-Identifier: GPL-3.0-or-later
"""Hardware characteristics of a light, every value with its source and confidence.

Independent from Home Assistant (unit tested in isolation).

Precedence when the same characteristic is known from several places:

1. the user (manual correction, or "unknown" when the user says a value is
   wrong and the right one is not known);
2. Home Assistant (what the device / its integration reports, e.g. the
   colour temperature range it accepts: this is what can actually be used);
3. the model library (manufacturer documentation first, then retailer and
   community sources);
4. values computed from the above (efficacy = lumens / watts).

When Home Assistant and the documentation disagree, the reported value is
used and the disagreement is kept as a *conflict* shown to the user.
Nothing is ever invented: a characteristic without a source is absent.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse


class Confidence(StrEnum):
    """How much a value can be trusted (and where it comes from)."""

    USER = "user"  # entered or validated by the user
    REPORTED = "reported"  # reported by the device / its Home Assistant integration
    OFFICIAL = "official"  # manufacturer documentation (product page, data sheet)
    RETAILER = "retailer"  # retailer listing
    COMMUNITY = "community"  # community database (e.g. zigbee2mqtt.io)
    COMPUTED = "computed"  # derived from other values (e.g. efficacy)
    ESTIMATED = "estimated"  # approximation, never a measurement
    UNKNOWN = "unknown"  # explicitly unknown


# Domains of official manufacturer documentation.
OFFICIAL_DOMAINS = (
    "philips-hue.com",
    "philips.com",
    "signify.com",
    "meethue.com",
    "ikea.com",
    "ikea.net",
    "govee.com",
    "wizconnected.com",
    "nanoleaf.me",
    "lifx.com",
    "lifx.com.au",
    "yeelight.com",
    "mi.com",
    "tapo.com",
    "tp-link.com",
    "ledvance.com",
    "ledvance.de",
    "osram.com",
    "aqara.com",
    "aqara.cn",
    "paulmann.com",
    "mueller-licht.de",
    "mueller-licht.net",
    "tint-smarthome.de",
    "shelly.com",
    "shelly.cloud",
    # EU product database (EPREL): entries are registered by the manufacturer
    "eprel.ec.europa.eu",
)
RETAILER_DOMAINS = ("amazon.", "bestbuy.", "homedepot.", "walmart.", "fnac.", "boulanger.")

# Characteristics of the hardware layer (never preferences).
IDENTITY_FIELDS = (
    "manufacturer",
    "name",
    "model",
    "model_id",
    "model_numbers",
    "hw_version",
    "sw_version",
    "integration",
    "technology",
)
PHYSICAL_FIELDS = (
    "kind",
    "led_type",
    "base",
    "length_m",
    "lumens",
    "watts",
    "efficacy",
    "ct_min_k",
    "ct_max_k",
    "dimmable",
    "min_brightness_pct",
)
CAPABILITY_FIELDS = ("color_modes", "supports_transition", "effects")
ALL_FIELDS = IDENTITY_FIELDS + PHYSICAL_FIELDS + CAPABILITY_FIELDS
# Fields the user can correct in the UI.
EDITABLE_FIELDS = (
    "kind",
    "led_type",
    "base",
    "length_m",
    "lumens",
    "watts",
    "ct_min_k",
    "ct_max_k",
    "min_brightness_pct",
)
# Numeric fields compared between sources (tolerance for "same value").
COMPARE_TOLERANCE = {"ct_min_k": 60, "ct_max_k": 60, "lumens": 0.5, "watts": 0.05}

UNKNOWN_MARK = "__unknown__"


def confidence_for_source(source: str | None) -> Confidence:
    """Classify a documentation URL."""
    if not source:
        return Confidence.ESTIMATED
    host = urlparse(source).netloc.lower() if "://" in source else source.lower()
    if any(host == d or host.endswith("." + d) for d in OFFICIAL_DOMAINS):
        return Confidence.OFFICIAL
    if any(d in host for d in RETAILER_DOMAINS):
        return Confidence.RETAILER
    return Confidence.COMMUNITY


@dataclass(slots=True)
class HardwareValue:
    """One characteristic with its provenance."""

    value: Any
    confidence: Confidence
    source: str  # "Home Assistant (hue)", a URL, "user", "lumens / watts"...
    quote: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialise."""
        data = asdict(self)
        data["confidence"] = self.confidence.value
        return data


@dataclass(slots=True)
class Conflict:
    """Two sources disagree on a characteristic."""

    field: str
    used: HardwareValue
    other: HardwareValue


@dataclass(slots=True)
class HardwareProfile:
    """Merged hardware characteristics of one light."""

    values: dict[str, HardwareValue] = field(default_factory=dict)
    conflicts: list[Conflict] = field(default_factory=list)

    def get(self, name: str) -> Any:
        """Value of a characteristic (None when unknown)."""
        item = self.values.get(name)
        return None if item is None else item.value

    def confidence(self, name: str) -> Confidence:
        """Confidence of a characteristic."""
        item = self.values.get(name)
        return Confidence.UNKNOWN if item is None else item.confidence

    @property
    def lumens(self) -> float | None:
        """Nominal maximum luminous flux (lm), if documented."""
        value = self.get("lumens")
        return float(value) if isinstance(value, int | float) and value > 0 else None

    @property
    def is_strip(self) -> bool:
        """Light strips / ropes: flux depends on length, not a bulb."""
        return self.get("kind") in ("strip", "rope", "light_bar")

    def as_dict(self) -> dict[str, Any]:
        """Serialise (diagnostics, entity attributes)."""
        return {
            "values": {name: item.as_dict() for name, item in self.values.items()},
            "conflicts": [
                {"field": c.field, "used": c.used.as_dict(), "other": c.other.as_dict()}
                for c in self.conflicts
            ],
        }


def _same(name: str, first: Any, second: Any) -> bool:
    tolerance = COMPARE_TOLERANCE.get(name)
    if tolerance is not None and isinstance(first, int | float) and isinstance(second, int | float):
        return abs(first - second) <= tolerance
    return first == second


def merge_hardware(
    reported: dict[str, HardwareValue],
    documented: dict[str, HardwareValue],
    overrides: dict[str, Any] | None = None,
) -> HardwareProfile:
    """Merge the sources with the precedence described in the module doc."""
    overrides = overrides or {}
    profile = HardwareProfile()
    for name in ALL_FIELDS:
        if name in overrides:
            value = overrides[name]
            if value == UNKNOWN_MARK:
                profile.values[name] = HardwareValue(None, Confidence.UNKNOWN, "user")
            else:
                profile.values[name] = HardwareValue(value, Confidence.USER, "user")
            continue
        first = reported.get(name)
        second = documented.get(name)
        chosen = first if first is not None and first.value is not None else second
        if chosen is None or chosen.value is None:
            continue
        profile.values[name] = chosen
        if (
            first is not None
            and second is not None
            and first.value is not None
            and second.value is not None
            and not _same(name, first.value, second.value)
        ):
            profile.conflicts.append(Conflict(name, first, second))
    if "efficacy" not in profile.values:
        lumens, watts = profile.get("lumens"), profile.get("watts")
        if isinstance(lumens, int | float) and isinstance(watts, int | float) and watts > 0:
            profile.values["efficacy"] = HardwareValue(
                round(lumens / watts, 1), Confidence.COMPUTED, "lumens / watts"
            )
    return profile


def field_from_source(raw: Any) -> HardwareValue | None:
    """Catalog entry field ``{"value", "source", "quote"}`` → HardwareValue."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        if raw.get("value") is None:
            return None
        source = raw.get("source") or ""
        confidence = raw.get("confidence")
        return HardwareValue(
            raw["value"],
            Confidence(confidence) if confidence else confidence_for_source(source),
            source or "library",
            raw.get("quote"),
        )
    return HardwareValue(raw, Confidence.COMMUNITY, "library")
