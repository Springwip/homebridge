"""Robustness: damaged storage, full migration chain, child devices."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_homekit.const import DOMAIN

from .common import HUE_WHITE_AMBIANCE, FakeLights, enable_adaptive_lighting, setup_bridge

ENTRY_ID = "01ROBUSTNESS0000000000000"


def _lamp(hass: HomeAssistant) -> FakeLights:
    lights = FakeLights(hass)
    lights.register()
    lights.add(
        "light.lamp",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    return lights


async def test_damaged_storage_does_not_break_the_bridge(hass: HomeAssistant, hass_storage) -> None:
    hass_storage[f"{DOMAIN}.{ENTRY_ID}"] = {
        "version": 1,
        "key": f"{DOMAIN}.{ENTRY_ID}",
        "data": {
            "aids": None,
            "iids": "garbage",
            "adaptive_lighting": {"light.lamp": {"not": "a transition"}},
            "capabilities": {"light.lamp": 42},
            "brightness_suspensions": {"light.lamp": {"until": "not a date"}},
        },
    }
    _lamp(hass)
    entry = await setup_bridge(hass, ["light.lamp"], entry_id=ENTRY_ID)
    bridge = entry.runtime_data
    assert bridge.running and "light.lamp" in bridge.accessories
    acc = bridge.accessories["light.lamp"]
    assert not acc.adaptive_active and not acc.brightness.suspended
    enable_adaptive_lighting(acc)  # works normally afterwards
    await hass.async_block_till_done()
    assert acc.adaptive_active


async def test_migration_chain_from_0_5_configuration(hass: HomeAssistant) -> None:
    """Configuration 1.2 (0.5): legacy functions, own curves, two per-light stores."""
    _lamp(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Old",
        version=1,
        minor_version=2,
        data={"bridge_name": "Old", "port": 21097},
        options={
            "entities": ["light.lamp"],
            "bridge_enabled": True,
            "transition": 0,
            "min_mired_delta": 2,
            "detect_external_changes": True,
            "light_settings": {"light.lamp": {"temperature_offset": 5}},
            "adaptive_brightness": {
                "enabled": True,
                "global": {"curve": [["00:00", 50]]},
                "rooms": {},
                "functions": {"ceiling": {"factor": 1.2}},
                "lights": {"light.lamp": {"function": "ceiling", "curve": [["00:00", 30]]}},
            },
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.minor_version == 4
    options = entry.options
    assert options["lights"]["light.lamp"] == {
        "temperature_offset": 5,  # HomeKit setting, from light_settings
        "function": "main",  # renamed
        "curve": [["00:00", 30]],
        "mode": "curve",  # its own curve was an explicit choice
    }
    assert options["adaptive_brightness"]["functions"] == {"main": {"factor": 1.2}}
    assert "mode" not in options["adaptive_brightness"]["global"]  # global: solar
    bridge = entry.runtime_data
    assert bridge.accessories["light.lamp"].caps.temperature_offset == 5
    assert bridge.brightness_profile("light.lamp").function == "main"


async def test_light_on_a_child_device_is_identified_by_its_parent(hass: HomeAssistant) -> None:
    registry = dr.async_get(hass)
    from custom_components.adaptive_homekit.device_library import get_library

    hue = MockConfigEntry(domain="hue")
    hue.add_to_hass(hass)
    parent = registry.async_get_or_create(
        config_entry_id=hue.entry_id,
        identifiers={("hue", "bridge-light")},
        manufacturer="Signify Netherlands B.V.",
        model="Hue color lamp",
    )
    child = registry.async_get_or_create_child(
        config_entry_id=hue.entry_id,
        parent_device_id=parent.id,
        identifiers={("hue", "bridge-light-segment")},
        name="Segment",
    )
    er.async_get(hass).async_get_or_create(
        "light", "hue", "segment", suggested_object_id="lamp", device_id=child.id
    )
    _lamp(hass)
    await setup_bridge(hass, ["light.lamp"])
    identity = get_library(hass).identity("light.lamp")
    assert identity.manufacturer == "Signify Netherlands B.V."
    assert identity.model == "Hue color lamp"


def test_repair_keeps_every_valid_accessory_id() -> None:
    from custom_components.adaptive_homekit.storage import sanitize

    data, repaired = sanitize(
        {
            "aids": {"reg-a": 2, "reg-b": "x", "reg-c": True, "reg-d": 7},
            "iids": {"2": {"Lightbulb": 9, "bad": None}, "7": []},
            "adaptive_lighting": {"light.a": {"curve": []}, "light.b": "garbage"},
        }
    )
    assert data["aids"] == {"reg-a": 2, "reg-d": 7}  # ids Apple Home knows are kept
    assert data["iids"] == {"2": {"Lightbulb": 9}}
    assert data["adaptive_lighting"] == {"light.a": {"curve": []}}
    assert data["capabilities"] == {} and data["brightness_suspensions"] == {}
    assert repaired == ["aids", "iids", "adaptive_lighting"]
    assert sanitize(None) == ({s: {} for s in data}, [])  # first start: nothing to repair


async def test_port_in_use_leaves_nothing_behind_and_retries(hass: HomeAssistant, freezer) -> None:
    """The HomeKit port is taken: setup is retried later, no listener stays behind."""
    from datetime import timedelta

    from homeassistant.config_entries import ConfigEntryState
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    from custom_components.adaptive_homekit.const import (
        CONF_BRIDGE_ENABLED,
        CONF_BRIDGE_NAME,
        CONF_ENTITIES,
        CONF_PORT,
    )

    lights = FakeLights(hass)
    lights.register()
    lights.add("light.lamp", HUE_WHITE_AMBIANCE, state="on", brightness=128)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=4,
        title="Busy",
        data={CONF_BRIDGE_NAME: "Busy", CONF_PORT: 21099},
        options={CONF_ENTITIES: ["light.lamp"], CONF_BRIDGE_ENABLED: True},
    )
    entry.add_to_hass(hass)
    busy = patch(
        "pyhap.accessory_driver.AccessoryDriver.async_start",
        AsyncMock(side_effect=OSError(98, "Address already in use")),
    )

    async def settle() -> None:
        # pending storage writes are flushed (2 s), before Home Assistant's own
        # retry (10 s or more)
        freezer.tick(timedelta(seconds=3))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    with busy:
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY
        await settle()
        listeners = hass.bus.async_listeners()  # the integration itself is loaded now
        for _ in range(3):  # retries while the port stays busy
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert entry.state is ConfigEntryState.SETUP_RETRY
            await settle()
        assert hass.bus.async_listeners() == listeners
    # the port is free again: the retry starts the bridge
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.running and "light.lamp" in entry.runtime_data.accessories
