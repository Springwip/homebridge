# SPDX-License-Identifier: GPL-3.0-or-later
"""Device Intelligence: identification and hardware characteristics of lights.

One library per Home Assistant instance (shared by every bridge):

* identification uses the entity and device registries (manufacturer, model,
  model id, versions, integration) and the entity's attributes — never the
  user-editable names;
* the model library ships with the integration (``device_library.json``,
  every value with its source) and can be refreshed from the project's
  repository. That download is a plain request for a static file: no
  identifier, serial number, model or configuration is sent, and the
  matching itself is always done locally. It only happens when a light is not
  identified (at most once a week) or when the user asks for it, and can be
  disabled;
* user decisions (chosen model, validation, corrections, "unknown") are
  stored here, separately from the brightness preferences: changing a room
  or a profile never changes hardware characteristics.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
import json
import logging
from pathlib import Path
from typing import Any

import aiohttp
from homeassistant.components.light import (
    ATTR_EFFECT_LIST,
    ATTR_MAX_COLOR_TEMP_KELVIN,
    ATTR_MIN_COLOR_TEMP_KELVIN,
    ATTR_SUPPORTED_COLOR_MODES,
    ColorMode,
    LightEntityFeature,
    brightness_supported,
    color_temp_supported,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .brightness_profiles import HardwareLimits
from .catalog import Catalog, CatalogModel, DeviceIdentity, MatchResult, MatchStatus
from .const import DOMAIN
from .hardware import (
    EDITABLE_FIELDS,
    Confidence,
    HardwareProfile,
    HardwareValue,
    merge_hardware,
)
from .helpers import main_device

_LOGGER = logging.getLogger(__name__)

BUNDLED_LIBRARY = Path(__file__).parent / "device_library.json"
# Static file of the project repository (same content as the bundled one, newer).
LIBRARY_URL = (
    "https://raw.githubusercontent.com/Springwip/homebridge/main/"
    "custom_components/adaptive_homekit/device_library.json"
)
REFRESH_AFTER = timedelta(days=7)
FETCH_TIMEOUT = 20
MAX_LIBRARY_BYTES = 2_000_000
STORAGE_KEY = f"{DOMAIN}.device_library"
STORAGE_VERSION = 1

TECHNOLOGY_BY_INTEGRATION = {
    "hue": "Zigbee (Hue Bridge)",
    "zha": "Zigbee (ZHA)",
    "deconz": "Zigbee (deCONZ)",
    "mqtt": "MQTT (e.g. Zigbee2MQTT)",
    "tradfri": "Zigbee (IKEA gateway)",
    "dirigera": "Zigbee / Matter (IKEA DIRIGERA)",
    "matter": "Matter",
    "homekit_controller": "HomeKit (HAP / Thread)",
    "govee_light_local": "Wi-Fi (LAN API)",
    "govee": "Wi-Fi (cloud API)",
    "wiz": "Wi-Fi",
    "lifx": "Wi-Fi",
    "yeelight": "Wi-Fi",
    "tplink": "Wi-Fi",
    "nanoleaf": "Wi-Fi / Thread",
}

# Groups of groups are followed this deep (and never in a loop).
MAX_GROUP_DEPTH = 2

COLOUR_MODES = {ColorMode.HS, ColorMode.RGB, ColorMode.RGBW, ColorMode.RGBWW, ColorMode.XY}


@dataclass(slots=True)
class HardwareInfo:
    """Everything known about one light."""

    entity_id: str
    identity: DeviceIdentity
    match: MatchResult
    model: CatalogModel | None
    model_source: str  # automatic | user | group | none
    validated: bool
    profile: HardwareProfile
    # Light groups: identified from their members (same model for all of them).
    group_members: list[str] = field(default_factory=list)
    group_models: dict[str, str | None] = field(default_factory=dict)

    @property
    def limits(self) -> HardwareLimits:
        """What the brightness engine uses."""
        lumens = self.profile.lumens
        minimum = self.profile.get("min_brightness_pct")
        return HardwareLimits(
            max_lumens=lumens,
            lumens_confidence=self.profile.confidence("lumens").value if lumens else None,
            min_brightness_pct=float(minimum) if isinstance(minimum, int | float) else None,
            is_strip=self.profile.is_strip,
        )

    def as_dict(self) -> dict[str, Any]:
        """Serialise (diagnostics / attributes) — no serial numbers involved."""
        return {
            "identity": {
                "manufacturer": self.identity.manufacturer,
                "model": self.identity.model,
                "model_id": self.identity.model_id,
                "hw_version": self.identity.hw_version,
                "sw_version": self.identity.sw_version,
                "integration": self.identity.integration,
            },
            "match": self.match.status.value,
            "candidates": [
                {"key": c.key, "score": c.score, "reason": c.reason} for c in self.match.candidates
            ],
            "model": self.model.key if self.model else None,
            "model_source": self.model_source,
            "validated": self.validated,
            "group_members": self.group_members,
            "hardware": self.profile.as_dict(),
        }


class DeviceLibrary:
    """Local library of light models and per-light hardware decisions."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.data: dict[str, Any] = {}
        self.bundled = Catalog()
        self.catalog = Catalog()
        self._refreshing = False
        # Result of the last download attempt: (status, reason), shown in the UI.
        self.last_refresh: tuple[str, str | None] | None = None
        # entity_id → (signature of what the result depends on, result)
        self._cache: dict[str, tuple[tuple[Any, ...], HardwareInfo]] = {}

    @callback
    def invalidate(self, _event: Any = None) -> None:
        """Decisions, catalogue or registries changed."""
        self._cache.clear()

    @callback
    def async_listen_registries(self) -> CALLBACK_TYPE:
        """Recompute identifications when devices or entities change."""
        unsubs = [
            self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self.invalidate),
            self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self.invalidate),
        ]

        @callback
        def _unsubscribe() -> None:
            for unsub in unsubs:
                unsub()

        return _unsubscribe

    # ------------------------------------------------------------ storage

    async def async_load(self) -> None:
        """Load the bundled library and the stored decisions."""
        raw = await self.hass.async_add_executor_job(_read_json, BUNDLED_LIBRARY)
        self.bundled = Catalog.from_dict(raw or {})
        data = await self._store.async_load() or {}
        data.setdefault("devices", {})
        data.setdefault("user_models", {"manufacturers": []})
        data.setdefault("settings", {"online": True})
        data.setdefault("remote", None)
        self.data = data
        self._rebuild_catalog()

    def _save(self) -> None:
        self._store.async_delay_save(lambda: self.data, 2)

    def _rebuild_catalog(self) -> None:
        catalog = self.bundled
        remote = self.data.get("remote") or {}
        if remote.get("data") and int(remote.get("version", 0)) > self.bundled.version:
            try:
                catalog = Catalog.from_dict(remote["data"])
            except KeyError, TypeError, ValueError:
                _LOGGER.warning("Ignoring an invalid downloaded model library")
        user = Catalog.from_dict(self.data["user_models"], origin="user")
        self.catalog = catalog.merged_with(user)
        self.invalidate()

    @property
    def online_enabled(self) -> bool:
        """Downloads of the model library are allowed."""
        return bool(self.data["settings"].get("online", True))

    def set_online(self, enabled: bool) -> None:
        """Allow / forbid downloads of the model library."""
        self.data["settings"]["online"] = bool(enabled)
        self._save()

    # ------------------------------------------------------- identification

    def identity(self, entity_id: str) -> DeviceIdentity:
        """What the registries know about a light."""
        entry = er.async_get(self.hass).async_get(entity_id)
        device = main_device(self.hass, entry.device_id if entry else None)
        return DeviceIdentity(
            manufacturer=device.manufacturer if device else None,
            model=device.model if device else None,
            model_id=device.model_id if device else None,
            hw_version=device.hw_version if device else None,
            sw_version=device.sw_version if device else None,
            integration=entry.platform if entry else None,
        )

    def reported(self, entity_id: str, identity: DeviceIdentity) -> dict[str, HardwareValue]:
        """Characteristics reported by Home Assistant (device + entity attributes)."""
        source = f"Home Assistant ({identity.integration or 'entity'})"
        values: dict[str, Any] = {
            "manufacturer": identity.manufacturer,
            "model": identity.model,
            "model_id": identity.model_id,
            "hw_version": identity.hw_version,
            "sw_version": identity.sw_version,
            "integration": identity.integration,
            "technology": TECHNOLOGY_BY_INTEGRATION.get(identity.integration or ""),
        }
        state = self.hass.states.get(entity_id)
        if state is not None and state.attributes.get(ATTR_SUPPORTED_COLOR_MODES):
            attrs = state.attributes
            modes = {ColorMode(m) for m in attrs[ATTR_SUPPORTED_COLOR_MODES]}
            values["color_modes"] = sorted(m.value for m in modes)
            values["dimmable"] = brightness_supported(modes)
            features = attrs.get(ATTR_SUPPORTED_FEATURES) or 0
            values["supports_transition"] = bool(features & LightEntityFeature.TRANSITION)
            if attrs.get(ATTR_EFFECT_LIST):
                values["effects"] = list(attrs[ATTR_EFFECT_LIST])
            if color_temp_supported(modes):
                values["ct_min_k"] = attrs.get(ATTR_MIN_COLOR_TEMP_KELVIN)
                values["ct_max_k"] = attrs.get(ATTR_MAX_COLOR_TEMP_KELVIN)
        return {
            name: HardwareValue(value, Confidence.REPORTED, source)
            for name, value in values.items()
            if value not in (None, "", [])
        }

    def _decision(self, entity_id: str) -> dict[str, Any]:
        return self.data["devices"].get(entity_id) or {}

    def _signature(self, entity_id: str, depth: int = 0) -> tuple[Any, ...]:
        """The state attributes the result depends on (rarely change), members included."""
        state = self.hass.states.get(entity_id)
        if state is None:
            return ()
        attrs = state.attributes
        members = self.group_members(entity_id) if depth < MAX_GROUP_DEPTH else []
        return (
            tuple(attrs.get(ATTR_SUPPORTED_COLOR_MODES) or ()),
            attrs.get(ATTR_SUPPORTED_FEATURES),
            attrs.get(ATTR_MIN_COLOR_TEMP_KELVIN),
            attrs.get(ATTR_MAX_COLOR_TEMP_KELVIN),
            tuple(attrs.get(ATTR_EFFECT_LIST) or ()),
            tuple((m, self._signature(m, depth + 1)) for m in members),
        )

    def group_members(self, entity_id: str) -> list[str]:
        """Member lights of a light group (Home Assistant lists them in ``entity_id``)."""
        state = self.hass.states.get(entity_id)
        members = state.attributes.get(ATTR_ENTITY_ID) if state else None
        if not isinstance(members, list | tuple):
            return []
        return [
            m for m in members if isinstance(m, str) and m.startswith("light.") and m != entity_id
        ]

    def hardware(self, entity_id: str, depth: int = 0) -> HardwareInfo:
        """Identify a light and merge its characteristics (cached)."""
        signature = self._signature(entity_id)
        cached = self._cache.get(entity_id)
        if cached is not None and cached[0] == signature:
            return cached[1]
        info = self._compute_hardware(entity_id, depth)
        self._cache[entity_id] = (signature, info)
        return info

    def _compute_hardware(self, entity_id: str, depth: int = 0) -> HardwareInfo:
        identity = self.identity(entity_id)
        match = self.catalog.match(identity)
        decision = self._decision(entity_id)
        model: CatalogModel | None = None
        model_source = "none"
        members: list[str] = []
        member_models: dict[str, str | None] = {}
        if decision.get("model_set"):
            key = decision.get("model_key")
            model = self.catalog.models.get(key) if key else None
            model_source = "user"
        elif match.best:
            model = self.catalog.models.get(match.best)
            model_source = "automatic"
        elif depth < MAX_GROUP_DEPTH and (members := self.group_members(entity_id)):
            # A light group has no device of its own: identify it from its members.
            infos = [self.hardware(m, depth + 1) for m in members]
            member_models = {i.entity_id: i.model.key if i.model else None for i in infos}
            keys = set(member_models.values())
            if len(keys) == 1 and None not in keys:
                first = infos[0]
                identity, match, model, model_source = (
                    first.identity,
                    first.match,
                    first.model,
                    "group",
                )
        documented = model.fields() if model else {}
        profile = merge_hardware(
            self.reported(entity_id, identity), documented, decision.get("overrides") or {}
        )
        return HardwareInfo(
            entity_id=entity_id,
            identity=identity,
            match=match,
            model=model,
            model_source=model_source,
            validated=bool(decision.get("validated")),
            profile=profile,
            group_members=members,
            group_models=member_models,
        )

    def limits(self, entity_id: str) -> HardwareLimits:
        """Hardware data used by Adaptive Brightness."""
        return self.hardware(entity_id).limits

    # ---------------------------------------------------------- decisions

    def _update(self, entity_id: str, **changes: Any) -> None:
        decision = dict(self._decision(entity_id))
        decision.update(changes)
        self.data["devices"][entity_id] = decision
        self._cache.clear()  # also the groups this light belongs to
        self._save()

    def set_model(self, entity_id: str, model_key: str | None) -> None:
        """The user chose the model (None: "not in the library")."""
        if model_key is not None and model_key not in self.catalog.models:
            raise KeyError(model_key)
        self._update(entity_id, model_set=True, model_key=model_key, validated=False)

    def reset_model(self, entity_id: str) -> None:
        """Back to automatic identification."""
        self._update(entity_id, model_set=False, model_key=None, validated=False)

    def validate(self, entity_id: str, validated: bool = True) -> None:
        """The user confirmed the characteristics."""
        self._update(entity_id, validated=validated)

    def set_override(self, entity_id: str, name: str, value: Any) -> None:
        """Correct a characteristic (``UNKNOWN_MARK``: unknown, None: remove)."""
        if name not in EDITABLE_FIELDS:
            raise KeyError(name)
        overrides = dict(self._decision(entity_id).get("overrides") or {})
        if value is None:
            overrides.pop(name, None)
        else:
            overrides[name] = value
        self._update(entity_id, overrides=overrides)

    def forget(self, entity_id: str) -> None:
        """Drop every decision about a light."""
        self._cache.clear()
        if self.data["devices"].pop(entity_id, None) is not None:
            self._save()

    # -------------------------------------------------------- online library

    def needs_lookup(self, entity_ids: list[str]) -> bool:
        """Some light is not identified (unknown or ambiguous)."""
        return any(
            self.hardware(e).match.status in (MatchStatus.UNKNOWN, MatchStatus.AMBIGUOUS)
            and not self._decision(e).get("model_set")
            for e in entity_ids
        )

    def is_stale(self) -> bool:
        """The downloaded library is older than a week (or missing)."""
        remote = self.data.get("remote") or {}
        fetched = dt_util.parse_datetime(remote.get("fetched_at") or "")
        return fetched is None or dt_util.utcnow() - fetched > REFRESH_AFTER

    async def async_refresh(self, force: bool = False) -> str:
        """Download the latest model library (privacy-safe, see module doc).

        Returns ``disabled``, ``fresh``, ``updated``, ``unchanged`` or ``failed``.
        """
        if not self.online_enabled:
            return "disabled"
        if not force and not self.is_stale():
            return "fresh"
        if self._refreshing:
            return "busy"
        self._refreshing = True
        try:
            data = await self._download()
            Catalog.from_dict(data)  # validates the format
        except Exception as err:
            reason = f"{type(err).__name__}: {err}" if str(err) else type(err).__name__
            self.last_refresh = ("failed", reason)
            # Asked by the user: say it; automatic weekly attempt: stay quiet.
            log = _LOGGER.warning if force else _LOGGER.info
            log("Model library not downloaded from %s: %s", LIBRARY_URL, reason)
            return "failed"
        finally:
            self._refreshing = False
        previous = (self.data.get("remote") or {}).get("version")
        self.data["remote"] = {
            "data": data,
            "version": int(data.get("version", 0)),
            "fetched_at": dt_util.utcnow().isoformat(),
        }
        self._rebuild_catalog()
        self._save()
        status = "updated" if previous != self.data["remote"]["version"] else "unchanged"
        self.last_refresh = (status, None)
        _LOGGER.info("Model library version %s downloaded (%s)", data.get("version"), status)
        return status

    async def _download(self) -> dict[str, Any]:
        """The library file, read completely (in chunks) and size-limited."""
        session = async_get_clientsession(self.hass)
        async with session.get(
            LIBRARY_URL,
            timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT),
            headers={"User-Agent": "adaptive-homekit-library"},
        ) as response:
            if response.status != 200:
                raise aiohttp.ClientError(f"HTTP {response.status}")
            body = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                body.extend(chunk)
                if len(body) > MAX_LIBRARY_BYTES:
                    raise ValueError("library too large")
        data = json.loads(bytes(body))
        if not isinstance(data, dict):
            raise ValueError("not a model library")
        return data

    def white_mode(self, entity_id: str) -> bool:
        """The light is in a white mode (lumens are rated in white)."""
        state = self.hass.states.get(entity_id)
        mode = state.attributes.get("color_mode") if state else None
        return mode not in COLOUR_MODES


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        _LOGGER.warning("Cannot read the bundled model library %s", path)
        return None


def get_library(hass: HomeAssistant) -> DeviceLibrary | None:
    """The shared library (None before the integration is set up)."""
    return hass.data.get(DOMAIN, {}).get("library")
