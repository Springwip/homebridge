"""Test helpers: simulated lights and a HomeKit controller."""

from __future__ import annotations

from dataclasses import dataclass, field
import time
from typing import Any

from homeassistant.const import ATTR_ENTITY_ID, ATTR_FRIENDLY_NAME, ATTR_SUPPORTED_FEATURES
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.util.color import color_hs_to_xy, color_temperature_to_hs
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_homekit.accessory import LightAccessory
from custom_components.adaptive_homekit.const import (
    CONF_BRIDGE_ENABLED,
    CONF_BRIDGE_NAME,
    CONF_DETECT_EXTERNAL_CHANGES,
    CONF_ENTITIES,
    CONF_LIGHT_SETTINGS,
    CONF_MIN_MIRED_DELTA,
    CONF_PORT,
    CONF_TRANSITION,
    DOMAIN,
)

from .al_payloads import build_disable, build_update, daily_curve

CLIENT = ("192.168.1.50", 55555)

HUE_WHITE_AMBIANCE = {
    "supported_color_modes": ["color_temp"],
    "min_color_temp_kelvin": 2202,
    "max_color_temp_kelvin": 6535,
    ATTR_SUPPORTED_FEATURES: 44,  # effect | flash | transition
}
HUE_COLOR = {
    "supported_color_modes": ["color_temp", "xy"],
    "min_color_temp_kelvin": 2000,
    "max_color_temp_kelvin": 6535,
    ATTR_SUPPORTED_FEATURES: 44,
}
GOVEE_RGB = {"supported_color_modes": ["rgb"], ATTR_SUPPORTED_FEATURES: 4}
GOVEE_CT = {
    "supported_color_modes": ["color_temp", "rgb"],
    "min_color_temp_kelvin": 2000,
    "max_color_temp_kelvin": 9000,
    ATTR_SUPPORTED_FEATURES: 4,
}
DIMMER = {"supported_color_modes": ["brightness"], ATTR_SUPPORTED_FEATURES: 0}
ON_OFF = {"supported_color_modes": ["onoff"], ATTR_SUPPORTED_FEATURES: 0}


@dataclass
class FakeLights:
    """Registers light.turn_on/turn_off and simulates the devices."""

    hass: HomeAssistant
    calls: list[ServiceCall] = field(default_factory=list)
    fail: bool = False

    def add(self, entity_id: str, base: dict[str, Any], state: str = "off", **attrs: Any) -> None:
        """Create a light."""
        attributes = {ATTR_FRIENDLY_NAME: entity_id.split(".")[1].replace("_", " ").title()}
        attributes.update(base)
        attributes.update(attrs)
        self.hass.states.async_set(entity_id, state, attributes)

    def register(self) -> None:
        """Register the services."""
        self.hass.services.async_register("light", "turn_on", self._turn_on)
        self.hass.services.async_register("light", "turn_off", self._turn_off)

    def calls_for(self, entity_id: str) -> list[dict[str, Any]]:
        """Service data of the calls targeting ``entity_id``."""
        out = []
        for call in self.calls:
            targets = call.data.get(ATTR_ENTITY_ID)
            targets = [targets] if isinstance(targets, str) else (targets or [])
            if entity_id in targets:
                out.append({"service": call.service, **call.data})
        return out

    def report(
        self, entity_id: str, state: str = "on", context: Context | None = None, **attrs: Any
    ) -> None:
        """Simulate a state pushed by the light's own integration."""
        current = self.hass.states.get(entity_id)
        attributes = dict(current.attributes) if current else {}
        attributes.update(attrs)
        self.hass.states.async_set(entity_id, state, attributes, context=context)

    async def _turn_on(self, call: ServiceCall) -> None:
        self.calls.append(call)
        if self.fail:
            raise ValueError("device offline")
        entity_ids = call.data[ATTR_ENTITY_ID]
        entity_ids = [entity_ids] if isinstance(entity_ids, str) else entity_ids
        for entity_id in entity_ids:
            current = self.hass.states.get(entity_id)
            attributes = dict(current.attributes)
            modes = attributes.get("supported_color_modes", [])
            if "brightness_pct" in call.data:
                attributes["brightness"] = round(call.data["brightness_pct"] * 255 / 100)
            elif "brightness" in call.data:
                attributes["brightness"] = call.data["brightness"]
            elif modes and modes != ["onoff"] and not attributes.get("brightness"):
                attributes["brightness"] = 255
            if "color_temp_kelvin" in call.data:
                # Real devices work in mired: emulate the rounding.
                mired = round(1_000_000 / call.data["color_temp_kelvin"])
                kelvin = round(1_000_000 / mired)
                attributes.update(
                    color_mode="color_temp",
                    color_temp_kelvin=kelvin,
                    hs_color=color_temperature_to_hs(kelvin),
                )
            if "hs_color" in call.data:
                hs = tuple(call.data["hs_color"])
                mode = "hs" if "hs" in modes else ("xy" if "xy" in modes else "rgb")
                attributes.update(
                    color_mode=mode,
                    hs_color=hs,
                    xy_color=color_hs_to_xy(*hs),
                    color_temp_kelvin=None,
                )
            if "color_mode" not in attributes and modes:
                attributes["color_mode"] = modes[0]
            self.hass.states.async_set(entity_id, "on", attributes, context=call.context)

    async def _turn_off(self, call: ServiceCall) -> None:
        self.calls.append(call)
        entity_ids = call.data[ATTR_ENTITY_ID]
        entity_ids = [entity_ids] if isinstance(entity_ids, str) else entity_ids
        for entity_id in entity_ids:
            current = self.hass.states.get(entity_id)
            self.hass.states.async_set(
                entity_id, "off", dict(current.attributes), context=call.context
            )


async def setup_bridge(
    hass: HomeAssistant,
    entities: list[str],
    light_settings: dict[str, Any] | None = None,
    entry_id: str | None = None,
    **options: Any,
) -> MockConfigEntry:
    """Create and load a bridge config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        version=1,
        minor_version=3,  # 1.3 layout on purpose: every test also runs the 1.4 migration
        title="Test bridge",
        data={CONF_BRIDGE_NAME: "Test bridge", CONF_PORT: 21099},
        options={
            CONF_ENTITIES: entities,
            CONF_BRIDGE_ENABLED: True,
            CONF_TRANSITION: 0,
            CONF_MIN_MIRED_DELTA: 2,
            CONF_DETECT_EXTERNAL_CHANGES: True,
            CONF_LIGHT_SETTINGS: light_settings or {},
            **options,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def iid(acc: LightAccessory, name: str) -> int:
    """iid of a characteristic of the Lightbulb service."""
    return acc.iid_manager.get_iid(acc.service.get_characteristic(name))


def hap_write(acc: LightAccessory, values: dict[str, Any], response: bool = False) -> dict | None:
    """Write characteristics like an iPhone would (through the HAP driver)."""
    chars = []
    for name, value in values.items():
        query = {"aid": acc.aid, "iid": iid(acc, name), "value": value}
        if response:
            query["r"] = True
        chars.append(query)
    return acc.driver.set_characteristics({"characteristics": chars}, CLIENT)


def hap_read(acc: LightAccessory, name: str) -> Any:
    """Read a characteristic (through the HAP driver)."""
    result = acc.driver.get_characteristics([f"{acc.aid}.{iid(acc, name)}"])
    return result["characteristics"][0].get("value")


def enable_adaptive_lighting(
    acc: LightAccessory, start_ms: int | None = None, entries=None
) -> dict | None:
    """Enable Adaptive Lighting from 'Apple Home' (write with response)."""
    payload = build_update(
        iid(acc, "ColorTemperature"),
        iid(acc, "Brightness"),
        start_ms if start_ms is not None else int(time.time() * 1000),
        entries or daily_curve(),
    )
    return hap_write(acc, {"TransitionControl": payload}, response=True)


def disable_adaptive_lighting(acc: LightAccessory) -> dict | None:
    """Disable Adaptive Lighting from 'Apple Home'."""
    return hap_write(
        acc, {"TransitionControl": build_disable(iid(acc, "ColorTemperature"))}, response=True
    )


def entity_id_of(hass: HomeAssistant, entry: MockConfigEntry, platform: str, key: str) -> str:
    """Entity id of one of our entities, from its unique id (naming-independent)."""
    from homeassistant.helpers import entity_registry as er

    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{entry.entry_id}_{key}")
    assert entity_id, f"{platform} {key} not registered"
    return entity_id
