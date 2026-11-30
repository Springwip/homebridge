"""Organisation of the entities: global / room / light / diagnostic."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_homekit.const import DOMAIN
from custom_components.adaptive_homekit.status import room_status

from .common import (
    HUE_WHITE_AMBIANCE,
    ON_OFF,
    FakeLights,
    enable_adaptive_lighting,
    hap_write,
    setup_bridge,
)
from .test_adaptive_brightness import ab

PARIS = ZoneInfo("Europe/Paris")
ENTRY_ID = "01TESTBRIDGEENTRY"


@pytest.fixture
async def home(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    """Living room: a Hue bulb with its own device + an on/off plug; bedroom: a lamp."""
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 11, 30, 20, 0, tzinfo=PARIS))
    lights = FakeLights(hass)
    lights.register()
    areas = ar.async_get(hass)
    living, bedroom = areas.async_create("Living room"), areas.async_create("Bedroom")
    hue = MockConfigEntry(domain="hue")
    hue.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=hue.entry_id,
        identifiers={("hue", "bulb-1")},
        name="Sofa bulb",
        manufacturer="Signify",
    )
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "light", "hue", "bulb-1", suggested_object_id="sofa", device_id=device.id
    )
    dr.async_get(hass).async_update_device(device.id, area_id=living.id)
    ent_reg.async_get_or_create("light", "test", "plug", suggested_object_id="plug")
    ent_reg.async_update_entity("light.plug", area_id=living.id)
    ent_reg.async_get_or_create("light", "test", "lamp", suggested_object_id="lamp")
    ent_reg.async_update_entity("light.lamp", area_id=bedroom.id)
    for entity_id in ("light.sofa", "light.lamp"):
        lights.add(
            entity_id,
            HUE_WHITE_AMBIANCE,
            state="on",
            brightness=128,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    lights.add("light.plug", ON_OFF, state="on")
    return {"lights": lights, "device": device, "living": living, "bedroom": bedroom}


def _device(hass: HomeAssistant, entry_id: str, identifier: str) -> dr.DeviceEntry:
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry_id)
    return next(d for d in devices if (DOMAIN, identifier) in d.identifiers)


def _ours(hass: HomeAssistant, entry_id: str) -> list[er.RegistryEntry]:
    return er.async_entries_for_config_entry(er.async_get(hass), entry_id)


def _by_key(hass: HomeAssistant, entry_id: str) -> dict[str, er.RegistryEntry]:
    prefix = f"{entry_id}_"
    return {e.unique_id.removeprefix(prefix): e for e in _ours(hass, entry_id)}


async def test_devices_and_levels(hass: HomeAssistant, home) -> None:
    entry = await setup_bridge(
        hass, ["light.sofa", "light.plug", "light.lamp"], adaptive_brightness=ab()
    )
    dev_reg = dr.async_get(hass)
    bridge_dev = _device(hass, entry.entry_id, entry.entry_id)
    entities = _by_key(hass, entry.entry_id)

    # Global level: the bridge device.
    for key in (
        "status",
        "adaptive_count",
        "brightness_controlled",
        "brightness_suspended",
        "adaptive_brightness",
        "bridge_enabled",
        "paired",
        "connected_controllers",
    ):
        assert entities[key].device_id == bridge_dev.id, key

    # Room level: one device per area, placed in it, under the bridge.
    living_dev = _device(hass, entry.entry_id, f"{entry.entry_id}_area_{home['living'].id}")
    assert living_dev.name == "Living room" and living_dev.area_id == home["living"].id
    assert living_dev.via_device_id == bridge_dev.id
    assert entities[f"room_state_{home['living'].id}"].device_id == living_dev.id
    assert (
        entities[f"room_state_{home['living'].id}"].entity_id
        == "sensor.living_room_adaptive_lighting"
    )
    assert (
        entities[f"room_target_{home['bedroom'].id}"].entity_id
        == "sensor.bedroom_target_brightness"
    )

    # Individual level: on the Hue device itself, which is left untouched.
    for key in (
        "adaptive_light_sofa",
        "suspended_light_sofa",
        "light_ab_light_sofa",
        "brightness_light_sofa",
        "model_light_sofa",
        "sync_light_sofa",
    ):
        assert entities[key].device_id == home["device"].id, key
    hue_dev = dev_reg.async_get(home["device"].id)
    assert hue_dev.name == "Sofa bulb" and hue_dev.manufacturer == "Signify"
    # A light without a device gets a small one of its own, in its area.
    plug_dev = dev_reg.async_get(entities["adaptive_light_plug"].device_id)
    assert plug_dev.name == "Plug" and plug_dev.area_id == home["living"].id
    assert plug_dev.via_device_id == bridge_dev.id

    # Brightness-only entities are not created for an on/off plug (no duplicates).
    assert "suspended_light_plug" not in entities and "light_ab_light_plug" not in entities


async def test_visibility(hass: HomeAssistant, home) -> None:
    entry = await setup_bridge(hass, ["light.sofa"], adaptive_brightness=ab())
    entities = _by_key(hass, entry.entry_id)
    for key in ("model_light_sofa", "sync_light_sofa", "connected_controllers"):
        assert entities[key].entity_category is EntityCategory.DIAGNOSTIC, key
        assert entities[key].disabled_by is er.RegistryEntryDisabler.INTEGRATION, key
    assert entities["paired"].entity_category is EntityCategory.DIAGNOSTIC
    assert entities["bridge_enabled"].entity_category is EntityCategory.CONFIG
    assert entities["reset_pairing"].disabled_by is er.RegistryEntryDisabler.INTEGRATION
    for key in ("adaptive_light_sofa", "light_ab_light_sofa", "brightness_light_sofa", "status"):
        assert entities[key].entity_category is None and entities[key].disabled_by is None, key
    # Friendly names: "<device> <entity>", no light name repeated in the entity name.
    state = hass.states.get(entities["brightness_light_sofa"].entity_id)
    assert state.attributes["friendly_name"] == "Sofa bulb Target brightness"
    # Attributes of 0.6 are unchanged.
    assert {"light", "level", "target", "hardware"} <= set(state.attributes)
    al = hass.states.get(entities["adaptive_light_sofa"].entity_id).attributes
    assert {"exposed", "compatibility", "supported_color_modes", "min_kelvin", "emulated"} <= set(
        al
    )


async def test_existing_entity_ids_are_kept(hass: HomeAssistant, home) -> None:
    """Entities registered by 0.6 keep their entity ids (history, automations)."""
    ent_reg = er.async_get(hass)
    old = {
        (
            "binary_sensor",
            "adaptive_light_sofa",
        ): "binary_sensor.test_bridge_sofa_adaptive_lighting",
        ("sensor", "brightness_light_sofa"): "sensor.test_bridge_sofa_target_brightness",
        ("sensor", "status"): "sensor.test_bridge_status",
        ("sensor", "adaptive_count"): "sensor.test_bridge_lights_with_adaptive_lighting",
        ("sensor", "brightness_controlled"): "sensor.test_bridge_lights_under_adaptive_brightness",
        ("switch", "bridge_enabled"): "switch.test_bridge_bridge",
        ("switch", "adaptive_brightness"): "switch.test_bridge_adaptive_brightness",
        ("binary_sensor", "paired"): "binary_sensor.test_bridge_paired_with_apple_home",
    }
    for (platform, key), entity_id in old.items():
        ent_reg.async_get_or_create(
            platform, DOMAIN, f"{ENTRY_ID}_{key}", suggested_object_id=entity_id.split(".")[1]
        )
    entry = await setup_bridge(hass, ["light.sofa"], entry_id=ENTRY_ID, adaptive_brightness=ab())
    for (platform, key), entity_id in old.items():
        assert ent_reg.async_get_entity_id(platform, DOMAIN, f"{ENTRY_ID}_{key}") == entity_id
        assert hass.states.get(entity_id) is not None, entity_id
    # ... and they now live on the right device.
    assert (
        ent_reg.async_get("sensor.test_bridge_sofa_target_brightness").device_id
        == home["device"].id
    )
    assert entry.state.value == "loaded"


async def test_room_and_light_states(hass: HomeAssistant, home) -> None:
    entry = await setup_bridge(
        hass, ["light.sofa", "light.plug", "light.lamp"], adaptive_brightness=ab()
    )
    entities = _by_key(hass, entry.entry_id)
    bridge = entry.runtime_data
    room = hass.states.get(entities[f"room_state_{home['living'].id}"].entity_id)
    assert room.state == "active"  # sofa under Adaptive Brightness; the plug is not compatible
    assert room.attributes["lights_count"] == 2 and room.attributes["compatible"] == 1
    assert hass.states.get(entities[f"room_target_{home['living'].id}"].entity_id).state == "50"

    # Manual suspension shows on the light and the room.
    bridge.accessories["light.sofa"].brightness.suspend("manual", "test", minutes=30)
    bridge.accessories["light.sofa"].dispatch_light()
    await hass.async_block_till_done()
    suspended = hass.states.get(entities["suspended_light_sofa"].entity_id)
    assert suspended.state == "on" and suspended.attributes["reason"] == "manual"
    assert room_status(bridge, home["living"].id)["state"] == "suspended"

    # Adaptive Lighting from Apple Home on the lamp.
    enable_adaptive_lighting(bridge.accessories["light.lamp"])
    await hass.async_block_till_done()
    assert hass.states.get(entities["adaptive_light_lamp"].entity_id).state == "on"


async def test_per_light_adaptive_brightness_switch(hass: HomeAssistant, home) -> None:
    entry = await setup_bridge(hass, ["light.sofa", "light.lamp"], adaptive_brightness=ab())
    entities = _by_key(hass, entry.entry_id)
    switch = entities["light_ab_light_sofa"].entity_id
    assert hass.states.get(switch).state == "on"  # inherited from the global profile
    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(switch).state == "off"
    assert entry.options["adaptive_brightness"]["lights"]["light.sofa"] == {"enabled": False}
    assert not entry.runtime_data.accessories["light.sofa"].brightness.controlling
    assert entry.runtime_data.accessories["light.lamp"].brightness.controlling
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    await hass.async_block_till_done()
    assert "light.sofa" not in entry.options["adaptive_brightness"]["lights"]  # back to inherited
    assert hass.states.get(switch).attributes["setting_from"] == "global"


async def test_sync_diagnostic(hass: HomeAssistant, home) -> None:
    entry = await setup_bridge(hass, ["light.sofa"], adaptive_brightness=ab())
    entities = _by_key(hass, entry.entry_id)
    ent_reg = er.async_get(hass)
    for key in ("sync_light_sofa", "model_light_sofa"):
        ent_reg.async_update_entity(entities[key].entity_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    acc = entry.runtime_data.accessories["light.sofa"]
    hap_write(acc, {"Brightness": 30})  # a command from Apple Home
    await hass.async_block_till_done()
    sync = hass.states.get(entities["sync_light_sofa"].entity_id)
    assert sync.state in ("in_sync", "adjusting", "suspended")
    assert acc.last_command is not None and acc.last_error is None
    assert sync.attributes["last_command"] == acc.last_command
    assert hass.states.get(entities["model_light_sofa"].entity_id).state is not None
