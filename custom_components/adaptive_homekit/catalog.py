# SPDX-License-Identifier: GPL-3.0-or-later
"""Library of light models and identification of a device against it.

Independent from Home Assistant (unit tested in isolation).

A device is identified from what Home Assistant knows about it (manufacturer,
model, model id, SKU…), **never** from the user-editable entity or device
name. Identification never picks a product arbitrarily: when several models
match equally well, all of them are returned as candidates.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
import re
from typing import Any
import unicodedata

from .hardware import HardwareValue, field_from_source

# Manufacturer keys and the names integrations report for them.
MANUFACTURERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "philips_hue": ("Philips Hue (Signify)", ("signify", "philips", "hue")),
    "ikea": ("IKEA", ("ikea",)),
    "govee": ("Govee", ("govee",)),
    "wiz": ("WiZ", ("wiz",)),
    "nanoleaf": ("Nanoleaf", ("nanoleaf",)),
    "lifx": ("LIFX", ("lifx",)),
    "yeelight": ("Yeelight", ("yeelight", "yeelink")),
    "tplink_tapo": ("TP-Link Tapo", ("tp-link", "tplink", "tapo", "kasa")),
    "ledvance": ("Ledvance / OSRAM", ("ledvance", "osram", "sylvania")),
    # Aqara Zigbee devices report "LUMI" (Lumi United Technology).
    "aqara": ("Aqara", ("aqara", "lumi")),
    "paulmann": ("Paulmann", ("paulmann",)),
    # tint Zigbee devices report "MLI".
    "mueller_licht": (
        "Müller-Licht (tint)",
        ("müller-licht", "mueller-licht", "muller-licht", "mli", "tint"),
    ),
    "shelly": ("Shelly", ("shelly", "allterco")),
}

# Tokens that look like a product reference (LED2101G4, H6008, L530E, LCA001…).
_REFERENCE_RE = re.compile(r"\b[A-Z]{1,5}-?[0-9]{2,}[A-Z0-9]*\b")
_PARENTHESES_RE = re.compile(r"\(([^()]+)\)")
# Identifiers shorter than this are never used for partial matches.
_MIN_PARTIAL = 5


def normalise(text: str | None) -> str:
    """Case, accent and punctuation insensitive form ("TRÅDFRI" → "tradfri")."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text).casefold())
    return "".join(c for c in decomposed if c.isalnum())


def manufacturer_key(name: str | None) -> str | None:
    """Manufacturer key from a reported manufacturer name."""
    if not name:
        return None
    lowered = str(name).casefold()
    for key, (_display, aliases) in MANUFACTURERS.items():
        # Whole words only: "lumi" (Aqara) must not match "XYZ Luminaires".
        if any(re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", lowered) for alias in aliases):
            return key
    return None


class MatchStatus(StrEnum):
    """Result of an identification."""

    EXACT = "exact"  # one model, matched on an exact identifier
    PROBABLE = "probable"  # one model, partial match or manufacturer unknown
    AMBIGUOUS = "ambiguous"  # several models match equally: the user chooses
    UNKNOWN = "unknown"  # not in the library


@dataclass(slots=True)
class DeviceIdentity:
    """What Home Assistant knows about a light (from its registries)."""

    manufacturer: str | None = None
    model: str | None = None
    model_id: str | None = None
    hw_version: str | None = None
    sw_version: str | None = None
    integration: str | None = None

    @property
    def manufacturer_key(self) -> str | None:
        """Normalised manufacturer."""
        return manufacturer_key(self.manufacturer)

    def references(self) -> list[tuple[str, float, str]]:
        """Strings to look up, with their weight and description."""
        refs: list[tuple[str, float, str]] = []
        if self.model_id:
            refs.append((self.model_id, 1.0, "model id"))
        if self.model:
            refs.append((self.model, 0.95, "model"))
            for inner in _PARENTHESES_RE.findall(self.model):
                refs.append((inner, 0.95, "model reference"))
        for text in (self.model_id, self.model):
            for token in _REFERENCE_RE.findall(text or ""):
                refs.append((token, 0.9, "reference in model"))
        return refs


@dataclass(slots=True)
class CatalogModel:
    """One model of the library."""

    key: str
    manufacturer_key: str
    manufacturer: str
    name: str
    data: dict[str, Any]
    origin: str = "library"  # library | user

    @property
    def identifiers(self) -> list[str]:
        """Every reference this model is known by."""
        values = list(self.data.get("model_numbers") or [])
        values += list(self.data.get("ha_identifiers") or [])
        return [v for v in values if v]

    def fields(self) -> dict[str, HardwareValue]:
        """Documented characteristics with their sources."""
        out: dict[str, HardwareValue | None] = {}
        source = self.data.get("source") or "library"
        for name in ("lumens", "watts", "ct_min_k", "ct_max_k", "dimmable", "min_brightness_pct"):
            if (value := field_from_source(self.data.get(name))) is not None:
                out[name] = value
        for name in ("kind", "led_type", "base", "technology", "length_m"):
            raw = self.data.get(name)
            if isinstance(raw, dict):
                value = field_from_source(raw)
                if value is not None:
                    out[name] = value
            elif raw not in (None, ""):
                out[name] = field_from_source({"value": raw, "source": source})
        out["name"] = field_from_source({"value": self.name, "source": source})
        if numbers := self.data.get("model_numbers"):
            out["model_numbers"] = field_from_source({"value": list(numbers), "source": source})
        return {k: v for k, v in out.items() if v is not None}


@dataclass(slots=True)
class Candidate:
    """A model that matches a device."""

    key: str
    score: float
    reason: str


@dataclass(slots=True)
class MatchResult:
    """Identification of a device against the library."""

    status: MatchStatus
    candidates: list[Candidate] = field(default_factory=list)

    @property
    def best(self) -> str | None:
        """The model key when the match is not ambiguous."""
        if self.status in (MatchStatus.EXACT, MatchStatus.PROBABLE) and self.candidates:
            return self.candidates[0].key
        return None


class Catalog:
    """Searchable set of models (bundled library + user models)."""

    def __init__(self, models: Iterable[CatalogModel] = (), version: int = 0) -> None:
        self.version = version
        self.models: dict[str, CatalogModel] = {}
        self._index: dict[str, set[str]] = {}
        for model in models:
            self.add(model)

    def add(self, model: CatalogModel) -> None:
        """Add (or replace) a model."""
        self.models[model.key] = model
        for identifier in model.identifiers:
            norm = normalise(identifier)
            if norm:
                self._index.setdefault(norm, set()).add(model.key)

    @classmethod
    def from_dict(cls, data: dict[str, Any], origin: str = "library") -> Catalog:
        """Load the library format (see device_library.json)."""
        catalog = cls(version=int(data.get("version", 0)))
        for maker in data.get("manufacturers", []):
            mkey = maker.get("manufacturer_key") or manufacturer_key(maker.get("manufacturer"))
            for raw in maker.get("models", []):
                if not raw.get("key") or not raw.get("name"):
                    continue
                catalog.add(
                    CatalogModel(
                        key=raw["key"],
                        manufacturer_key=mkey or "other",
                        manufacturer=maker.get("manufacturer") or mkey or "",
                        name=raw["name"],
                        data=raw,
                        origin=origin,
                    )
                )
        return catalog

    def merged_with(self, other: Catalog) -> Catalog:
        """A new catalog with ``other``'s models added (they win on equal keys)."""
        merged = Catalog(version=max(self.version, other.version))
        for model in list(self.models.values()) + list(other.models.values()):
            merged.add(model)
        return merged

    def for_manufacturer(self, key: str | None) -> list[CatalogModel]:
        """Models of one manufacturer (all when ``key`` is None)."""
        models = [m for m in self.models.values() if key is None or m.manufacturer_key == key]
        return sorted(models, key=lambda m: m.name.casefold())

    def match(self, identity: DeviceIdentity) -> MatchResult:
        """Identify a device. Never chooses between equally good models."""
        maker = identity.manufacturer_key
        scores: dict[str, Candidate] = {}

        def consider(key: str, score: float, reason: str) -> None:
            model = self.models[key]
            if maker and model.manufacturer_key != maker:
                return  # identifiers of another manufacturer
            if not maker:
                score *= 0.8  # the manufacturer is not confirmed
            if key not in scores or scores[key].score < score:
                scores[key] = Candidate(key, round(score, 3), reason)

        for text, weight, label in identity.references():
            for key in self._index.get(normalise(text), ()):
                consider(key, weight, f"{label} '{text}'")
        if not scores and identity.model:
            # Partial match: a known reference contained in the model string
            model_norm = normalise(identity.model)
            for norm, keys in self._index.items():
                if len(norm) >= _MIN_PARTIAL and norm in model_norm:
                    for key in keys:
                        consider(key, 0.7, f"partial match '{norm}'")

        if not scores:
            return MatchResult(MatchStatus.UNKNOWN)
        ranked = sorted(scores.values(), key=lambda c: (-c.score, c.key))
        top = ranked[0].score
        best = [c for c in ranked if c.score == top]
        if len(best) > 1:
            return MatchResult(MatchStatus.AMBIGUOUS, ranked)
        status = MatchStatus.EXACT if top >= 0.9 and maker else MatchStatus.PROBABLE
        return MatchResult(status, ranked)
