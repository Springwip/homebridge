"""End-to-end behaviour inside Home Assistant (HAP server socket mocked).

HomeKit writes go through HAP-python's real ``set_characteristics`` path
(including write responses), exactly as when an iPhone talks to the bridge.
"""

from __future__ import annotations

import base64
from datetime import timedelta
import time
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.color import color_temperature_mired_to_kelvin
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.adaptive_homekit import tlv
from custom_components.adaptive_homekit.accessory import LightAccessory

from .al_payloads import HOUR, Entry
from .common import (
    DIMMER,
    GOVEE_CT,
    GOVEE_RGB,
    HUE_COLOR,
    HUE_WHITE_AMBIANCE,
    ON_OFF,
    FakeLights,
    disable_adaptive_lighting,
    enable_adaptive_lighting,
    entity_id_of,
    hap_read,
    hap_write,
    iid,
    setup_bridge,
)

AL_CHARS = {"ActiveTransitionCount", "TransitionControl", "SupportedTransitionConfiguration"}


@pytest.fixture
def lights(hass: HomeAssistant) -> FakeLights:
    fake = FakeLights(hass)
    fake.register()
    return fake


def char_names(acc: LightAccessory) -> set[str]:
    return {char.display_name for char in acc.service.characteristics}


def expected_kelvin(acc: LightAccessory, brightness: int) -> int:
    mired = acc.adaptive.compute_temperature(brightness)
    return acc._mired_to_kelvin(mired)


async def advance(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


# --------------------------------------------------------------- structure


async def test_accessory_structure_per_capability(hass: HomeAssistant, lights: FakeLights) -> None:
    """Adaptive Lighting characteristics only where the light can do it."""
    lights.add("light.ambiance", HUE_WHITE_AMBIANCE)
    lights.add("light.color", HUE_COLOR)
    lights.add("light.govee_ct", GOVEE_CT)
    lights.add("light.govee_rgb", GOVEE_RGB)
    lights.add("light.govee_emulated", GOVEE_RGB)
    lights.add("light.dimmer", DIMMER)
    lights.add("light.plug", ON_OFF)
    entry = await setup_bridge(
        hass,
        [
            "light.ambiance",
            "light.color",
            "light.govee_ct",
            "light.govee_rgb",
            "light.govee_emulated",
            "light.dimmer",
            "light.plug",
        ],
        light_settings={"light.govee_emulated": {"emulate_color_temp": True}},
    )
    acc = entry.runtime_data.accessories
    assert char_names(acc["light.ambiance"]) == {"On", "Brightness", "ColorTemperature"} | AL_CHARS
    assert (
        char_names(acc["light.color"])
        == {"On", "Brightness", "ColorTemperature", "Hue", "Saturation"} | AL_CHARS
    )
    assert char_names(acc["light.govee_ct"]) >= AL_CHARS
    assert char_names(acc["light.govee_rgb"]) == {"On", "Brightness", "Hue", "Saturation"}
    assert AL_CHARS | {"ColorTemperature"} <= char_names(acc["light.govee_emulated"])
    assert char_names(acc["light.dimmer"]) == {"On", "Brightness"}
    assert char_names(acc["light.plug"]) == {"On"}

    # colour temperature range of the device is advertised
    ct = acc["light.ambiance"].service.get_characteristic("ColorTemperature")
    assert ct.to_HAP()["minValue"] == 153 and ct.to_HAP()["maxValue"] == 454

    # the supported transition configuration points at the real iids
    amb = acc["light.ambiance"]
    raw = base64.b64decode(hap_read(amb, "SupportedTransitionConfiguration"))
    brightness_cfg, temperature_cfg = tlv.decode(raw)[1]
    assert tlv.decode(brightness_cfg)[1][0] == iid(amb, "Brightness")
    assert tlv.decode(temperature_cfg)[1][0] == iid(amb, "ColorTemperature")

    # unique, stable accessory ids
    aids = [a.aid for a in acc.values()]
    assert len(set(aids)) == len(aids) and 1 not in aids


async def test_accessories_info_hap_representation(hass: HomeAssistant, lights: FakeLights) -> None:
    """The whole /accessories payload serialises (as sent to the iPhone)."""
    lights.add("light.ambiance", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.ambiance"])
    bridge = entry.runtime_data.bridge
    payload = bridge.to_HAP()
    light = next(a for a in payload if a["aid"] != 1)
    service = next(s for s in light["services"] if s["type"] == "43")
    types = {c["type"]: c for c in service["characteristics"]}
    assert {"143", "144", "24B", "CE", "8", "25"} <= set(types)
    assert set(types["143"]["perms"]) == {"pr", "pw", "wr"}
    assert types["143"]["format"] == "tlv8"
    assert types["24B"]["value"] == 0


# ---------------------------------------------------------- basic control


async def test_homekit_controls_light(hass: HomeAssistant, lights: FakeLights) -> None:
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]

    hap_write(acc, {"On": True, "Brightness": 40})
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1] == {
        "service": "turn_on",
        "entity_id": "light.bed",
        "brightness_pct": 40,
    }
    assert hass.states.get("light.bed").state == "on"
    assert acc.char_on.value is True and acc.char_brightness.value == 40

    hap_write(acc, {"ColorTemperature": 250})
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1]["color_temp_kelvin"] == 4000

    hap_write(acc, {"Brightness": 0})
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1]["service"] == "turn_off"

    hap_write(acc, {"On": False})
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1]["service"] == "turn_off"
    assert acc.char_on.value is False


async def test_ha_state_is_mirrored(hass: HomeAssistant, lights: FakeLights) -> None:
    lights.add("light.color", HUE_COLOR)
    entry = await setup_bridge(hass, ["light.color"])
    acc = entry.runtime_data.accessories["light.color"]
    lights.report("light.color", brightness=51, color_mode="xy", hs_color=(120.0, 80.0))
    await hass.async_block_till_done()
    assert acc.char_on.value is True
    assert acc.char_brightness.value == 20
    assert acc.char_hue.value == 120 and acc.char_saturation.value == 80
    lights.report(
        "light.color", color_mode="color_temp", color_temp_kelvin=2500, hs_color=(30.0, 60.0)
    )
    await hass.async_block_till_done()
    assert acc.char_color_temp.value == 400


# ------------------------------------------------------- adaptive lighting


async def test_enable_adaptive_lighting(hass: HomeAssistant, lights: FakeLights) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]

    result = enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    # write response is returned to the controller
    assert result["characteristics"][0]["status"] == 0
    assert result["characteristics"][0]["value"]
    assert acc.adaptive_active
    assert hap_read(acc, "ActiveTransitionCount") == 1
    assert hap_read(acc, "TransitionControl")  # status readable
    assert lights.calls_for("light.bed")[-1] == {
        "service": "turn_on",
        "entity_id": "light.bed",
        "color_temp_kelvin": expected_kelvin(acc, 50),
    }
    assert (
        hass.states.get(entity_id_of(hass, entry, "binary_sensor", "adaptive_light_bed")).state
        == "on"
    )

    disable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    assert not acc.adaptive_active
    assert hap_read(acc, "ActiveTransitionCount") == 0
    assert (
        hass.states.get(entity_id_of(hass, entry, "binary_sensor", "adaptive_light_bed")).state
        == "off"
    )
    assert entry.runtime_data.storage.get_transition("light.bed") is None


async def test_periodic_updates_follow_curve_without_spam(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=255,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    now = int(time.time() * 1000)
    entries = [Entry(400, 0, 0), Entry(400, 0, HOUR, 0), Entry(200, 0, HOUR, 0)]
    enable_adaptive_lighting(acc, now, entries)
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1]["color_temp_kelvin"] == 2500

    # first hour: the curve is flat -> no new command at all
    lights.calls.clear()
    for _ in range(30):
        await advance(hass, freezer, 60)
    assert lights.calls_for("light.bed") == []

    # second hour: 400 -> 200 mired, one update per minute
    await advance(hass, freezer, 30 * 60)
    lights.calls.clear()
    kelvins = []
    for _ in range(60):
        await advance(hass, freezer, 60)
        kelvins.extend(c["color_temp_kelvin"] for c in lights.calls_for("light.bed"))
        lights.calls.clear()
    assert len(kelvins) >= 50
    assert kelvins == sorted(kelvins)  # getting cooler, never jumping back
    assert kelvins[-1] == 5000
    assert acc.adaptive_active  # our own updates are not "manual changes"

    # past the end of the curve AL turns itself off
    await advance(hass, freezer, 2 * 3600)
    assert not acc.adaptive_active


async def test_brightness_changes_adjust_temperature(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=255,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()

    # from HomeKit: one single command with both brightness and temperature
    lights.calls.clear()
    hap_write(acc, {"Brightness": 10})
    await hass.async_block_till_done()
    calls = lights.calls_for("light.bed")
    assert calls == [
        {
            "service": "turn_on",
            "entity_id": "light.bed",
            "brightness_pct": 10,
            "color_temp_kelvin": expected_kelvin(acc, 10),
        }
    ]

    # from Home Assistant (automation dims without colour): AL readjusts
    lights.calls.clear()
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.bed", "brightness_pct": 100}, blocking=True
    )
    await hass.async_block_till_done()
    await advance(hass, freezer, 1)
    calls = lights.calls_for("light.bed")
    assert calls[-1]["color_temp_kelvin"] == expected_kelvin(acc, 100)
    assert acc.adaptive_active


async def test_light_off_no_commands_then_applied_on_turn_on(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="off",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=6000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc)
    for _ in range(10):
        await advance(hass, freezer, 60)
    assert lights.calls_for("light.bed") == []

    # turned on from HomeKit: colour sent in the same command
    hap_write(acc, {"On": True})
    await hass.async_block_till_done()
    calls = lights.calls_for("light.bed")
    assert len(calls) == 1
    assert calls[0]["color_temp_kelvin"] == expected_kelvin(acc, 50)

    # turned off then on from Home Assistant (no colour): AL applies at once
    await hass.services.async_call("light", "turn_off", {"entity_id": "light.bed"}, blocking=True)
    lights.report("light.bed", state="off", color_temp_kelvin=6000)
    lights.calls.clear()
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.bed"}, blocking=True)
    await hass.async_block_till_done()
    calls = lights.calls_for("light.bed")
    assert calls[-1]["color_temp_kelvin"] == expected_kelvin(acc, 50)
    assert acc.adaptive_active


# ----------------------------------------------------------- manual changes


async def _al_light(hass: HomeAssistant, lights: FakeLights, base=HUE_COLOR, **options):
    lights.add(
        "light.bed",
        base,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"], **options)
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    assert acc.adaptive_active
    return entry, acc


async def test_manual_temperature_in_homekit_disables(
    hass: HomeAssistant, lights: FakeLights
) -> None:
    _, acc = await _al_light(hass, lights)
    hap_write(acc, {"ColorTemperature": 300})
    await hass.async_block_till_done()
    assert not acc.adaptive_active
    assert hap_read(acc, "ActiveTransitionCount") == 0
    assert lights.calls_for("light.bed")[-1]["color_temp_kelvin"] == 3333


async def test_manual_color_in_homekit_disables(hass: HomeAssistant, lights: FakeLights) -> None:
    _, acc = await _al_light(hass, lights)
    hap_write(acc, {"Hue": 240, "Saturation": 100})
    await hass.async_block_till_done()
    assert not acc.adaptive_active
    assert lights.calls_for("light.bed")[-1]["hs_color"] == (240.0, 100.0)


@pytest.mark.parametrize(
    "data",
    [
        {"color_temp_kelvin": 6000},
        {"hs_color": [10, 100]},
        {"rgb_color": [255, 0, 0]},
        {"effect": "candle"},
    ],
)
async def test_manual_change_from_home_assistant_disables(
    hass: HomeAssistant, lights: FakeLights, data: dict
) -> None:
    """UI, automations, scripts, scenes: any light.turn_on carrying colour."""
    _, acc = await _al_light(hass, lights)
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.bed", **data}, blocking=True
    )
    await hass.async_block_till_done()
    assert not acc.adaptive_active
    assert acc.last_disable_reason == "colour changed from Home Assistant"


async def test_area_targeted_colour_change_disables(
    hass: HomeAssistant, lights: FakeLights
) -> None:
    from homeassistant.helpers import area_registry as ar, entity_registry as er

    area = ar.async_get(hass).async_create("Bedroom")
    er.async_get(hass).async_get_or_create("light", "test", "bed-1", suggested_object_id="bed")
    er.async_get(hass).async_update_entity("light.bed", area_id=area.id)
    lights.add(
        "light.bed",
        HUE_COLOR,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    hass.bus.async_fire(
        "call_service",
        {
            "domain": "light",
            "service": "turn_on",
            "service_data": {"area_id": area.id, "color_temp_kelvin": 5000},
        },
    )
    await hass.async_block_till_done()
    assert not acc.adaptive_active


async def test_brightness_only_from_home_assistant_keeps_al(
    hass: HomeAssistant, lights: FakeLights
) -> None:
    _, acc = await _al_light(hass, lights)
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": "light.bed", "brightness": 30}, blocking=True
    )
    await hass.async_block_till_done()
    assert acc.adaptive_active


async def test_external_change_from_manufacturer_app_disables(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    """Change pushed by the Hue/Govee integration with no HA service call."""
    _, acc = await _al_light(hass, lights)
    await advance(hass, freezer, 30)  # outside the grace window of our command
    lights.report("light.bed", color_temp_kelvin=6500)
    await hass.async_block_till_done()
    assert not acc.adaptive_active
    assert acc.last_disable_reason == "colour changed outside HomeKit"


async def test_external_colour_mode_change_disables(
    hass: HomeAssistant, lights: FakeLights
) -> None:
    _, acc = await _al_light(hass, lights)
    lights.report("light.bed", color_mode="xy", hs_color=(300.0, 90.0), color_temp_kelvin=None)
    await hass.async_block_till_done()
    assert not acc.adaptive_active


async def test_external_detection_can_be_turned_off(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    _, acc = await _al_light(hass, lights, detect_external_changes=False)
    await advance(hass, freezer, 30)
    lights.report("light.bed", color_temp_kelvin=6500)
    await hass.async_block_till_done()
    assert acc.adaptive_active


async def test_own_updates_with_device_rounding_are_not_manual(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    """Hue reports a slightly different kelvin (mired rounding), late."""
    _, acc = await _al_light(hass, lights)
    target = acc.commands.colour.kelvin
    await advance(hass, freezer, 3)
    lights.report("light.bed", color_temp_kelvin=target + 12)  # no context
    await hass.async_block_till_done()
    assert acc.adaptive_active


async def test_automation_triggered_by_our_update_counts_as_manual(
    hass: HomeAssistant, lights: FakeLights
) -> None:
    """A context whose *parent* is ours is someone else's decision."""
    _, acc = await _al_light(hass, lights)
    bridge = acc.bridge
    own = Context()
    bridge.register_own_context(own)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": "light.bed", "color_temp_kelvin": 6000},
        blocking=True,
        context=Context(parent_id=own.id),
    )
    assert not acc.adaptive_active


# ------------------------------------------------------ throttled events


async def test_event_notifications_are_throttled(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=255,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    ct_iid = iid(acc, "ColorTemperature")
    now = int(time.time() * 1000)
    enable_adaptive_lighting(acc, now, [Entry(400, 0, 0), Entry(150, 0, HOUR, 0)])
    await hass.async_block_till_done()
    with patch.object(acc.driver, "publish") as publish:
        for _ in range(30):  # 30 minutes, temperature changes every minute
            await advance(hass, freezer, 60)
    ct_events = [c for c in publish.call_args_list if c.args[0].get("iid") == ct_iid]
    # notify interval threshold is 10 minutes -> ~3 events instead of 30
    assert 2 <= len(ct_events) <= 4


# ---------------------------------------------------- restart / persistence


async def test_restart_restores_adaptive_lighting_and_ids(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    aid, iids = acc.aid, acc.diagnostics()["iids"]
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    status_before = acc.adaptive.read_control()

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    restored = entry.runtime_data.accessories["light.bed"]
    assert restored is not acc
    assert restored.aid == aid
    assert restored.diagnostics()["iids"] == iids
    assert restored.adaptive_active
    assert hap_read(restored, "ActiveTransitionCount") == 1
    assert restored.adaptive.read_control() == status_before

    lights.calls.clear()
    await advance(hass, freezer, 90 * 60)
    assert lights.calls_for("light.bed")  # the schedule keeps running


async def test_restart_after_schedule_expired(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc, entries=[Entry(300, 0, 0), Entry(300, 0, HOUR, 0)])
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(hours=3))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not entry.runtime_data.accessories["light.bed"].adaptive_active
    assert entry.runtime_data.storage.get_transition("light.bed") is None


async def test_light_missing_at_startup_uses_cache(hass: HomeAssistant, lights: FakeLights) -> None:
    """A light whose integration loads late keeps its accessory (no duplicate)."""
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    aid = entry.runtime_data.accessories["light.bed"].aid
    await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_remove("light.bed")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    acc = entry.runtime_data.accessories["light.bed"]
    assert acc.aid == aid and acc.adaptive is not None

    lights.add("light.bed", HUE_WHITE_AMBIANCE, state="on", brightness=10)
    await hass.async_block_till_done()
    assert entry.runtime_data.accessories["light.bed"].char_on.value is True


async def test_light_created_after_start(hass: HomeAssistant, lights: FakeLights) -> None:
    entry = await setup_bridge(hass, ["light.late"])
    assert "light.late" not in entry.runtime_data.accessories
    lights.add("light.late", HUE_WHITE_AMBIANCE)
    await hass.async_block_till_done()
    assert "light.late" in entry.runtime_data.accessories


async def test_capability_change_rebuilds_with_same_aid(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add("light.bed", DIMMER)
    lights.add("light.desk", DIMMER)
    entry = await setup_bridge(hass, ["light.bed", "light.desk"])
    acc = entry.runtime_data.accessories["light.bed"]
    driver = acc.driver
    version = driver.state.config_version
    with (
        patch.object(driver, "persist") as persist,
        patch.object(driver, "async_persist") as async_persist,
        patch.object(driver, "async_update_advertisement") as advertise,
    ):
        lights.add("light.bed", HUE_WHITE_AMBIANCE)
        lights.add("light.desk", HUE_WHITE_AMBIANCE)
        await hass.async_block_till_done()
        freezer.tick(timedelta(seconds=1))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    new = entry.runtime_data.accessories["light.bed"]
    assert new is not acc and new.aid == acc.aid
    assert new.adaptive is not None
    # one configuration change for the burst, the file written off the loop
    assert driver.state.config_version == version + 1
    persist.assert_not_called()
    async_persist.assert_called_once()
    advertise.assert_called_once()
    # untouched characteristics keep their iid
    assert iid(new, "On") == iid(acc, "On")
    assert iid(new, "Brightness") == iid(acc, "Brightness")


# -------------------------------------------------- connection losses


async def test_unavailable_light_and_reconnection(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc, entries=[Entry(400, 0, 0), Entry(150, 0, 2 * HOUR, 0)])
    await hass.async_block_till_done()

    hass.states.async_set("light.bed", STATE_UNAVAILABLE, {})
    await hass.async_block_till_done()
    lights.calls.clear()
    for _ in range(15):
        await advance(hass, freezer, 60)
    assert lights.calls_for("light.bed") == []  # nothing sent to an offline light
    assert acc.adaptive_active  # still enabled
    assert acc.char_on.value is True  # last known value kept

    # the light comes back (with a stale temperature): updated at once
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1]["color_temp_kelvin"] == expected_kelvin(acc, 50)
    assert acc.adaptive_active


async def test_failing_service_does_not_break(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    lights.fail = True
    enable_adaptive_lighting(acc, entries=[Entry(400, 0, 0), Entry(150, 0, HOUR, 0)])
    await advance(hass, freezer, 60)
    assert acc.adaptive_active
    lights.fail = False
    await advance(hass, freezer, 60)
    assert hass.states.get("light.bed").attributes["color_temp_kelvin"] != 3000


# ------------------------------------------------------------- emulated


async def test_emulated_color_temperature_on_rgb_light(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    lights.add(
        "light.strip", GOVEE_RGB, state="on", brightness=200, color_mode="rgb", hs_color=(0.0, 0.0)
    )
    entry = await setup_bridge(
        hass, ["light.strip"], light_settings={"light.strip": {"emulate_color_temp": True}}
    )
    acc = entry.runtime_data.accessories["light.strip"]
    enable_adaptive_lighting(acc, entries=[Entry(400, 0, 0), Entry(150, 0, HOUR, 0)])
    await hass.async_block_till_done()
    call = lights.calls_for("light.strip")[-1]
    assert "hs_color" in call and "color_temp_kelvin" not in call
    for _ in range(5):
        await advance(hass, freezer, 60)
    assert acc.adaptive_active  # own hs updates are recognised
    await advance(hass, freezer, 30)
    lights.report("light.strip", hs_color=(240.0, 100.0))
    await hass.async_block_till_done()
    assert not acc.adaptive_active


# ---------------------------------------------------------------- scale


async def test_dozens_of_lights(hass: HomeAssistant, lights: FakeLights) -> None:
    ids = [f"light.l{i}" for i in range(60)]
    for entity_id in ids:
        lights.add(
            entity_id,
            HUE_COLOR,
            state="on",
            brightness=100,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    entry = await setup_bridge(hass, ids)
    bridge = entry.runtime_data
    assert len(bridge.accessories) == 60
    for acc in bridge.accessories.values():
        enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    assert sum(acc.adaptive_active for acc in bridge.accessories.values()) == 60
    # Global counters are refreshed once, coalesced, after the per-light changes.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert hass.states.get("sensor.test_bridge_adaptive_lighting_active_lights").state == "60"


async def test_mired_to_kelvin_conversion_respects_range(
    hass: HomeAssistant, lights: FakeLights
) -> None:
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(
        hass, ["light.bed"], light_settings={"light.bed": {"min_kelvin": 2700, "max_kelvin": 5000}}
    )
    acc = entry.runtime_data.accessories["light.bed"]
    assert acc._mired_to_kelvin(500) == 2700
    assert acc._mired_to_kelvin(100) == 5000
    assert acc._mired_to_kelvin(300) == color_temperature_mired_to_kelvin(300)


async def test_restored_lights_are_staggered(
    hass: HomeAssistant, lights: FakeLights, freezer: FrozenDateTimeFactory
) -> None:
    """After a restart, lights resume at slightly different times."""
    ids = [f"light.l{i}" for i in range(4)]
    for entity_id in ids:
        lights.add(
            entity_id,
            HUE_WHITE_AMBIANCE,
            state="on",
            brightness=128,
            color_mode="color_temp",
            color_temp_kelvin=6000,
        )
    entry = await setup_bridge(hass, ids)
    for acc in entry.runtime_data.accessories.values():
        enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(entry.entry_id)
    for entity_id in ids:  # lights drifted while Home Assistant was down
        lights.report(entity_id, color_temp_kelvin=6000)
    lights.calls.clear()
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await advance(hass, freezer, 0.1)
    first = {c.data["entity_id"] for c in lights.calls}
    await advance(hass, freezer, 2)
    assert len(first) < 4
    assert {c.data["entity_id"] for c in lights.calls} == set(ids)


async def test_stops_on_home_assistant_shutdown(hass: HomeAssistant, lights: FakeLights) -> None:
    from homeassistant.const import EVENT_HOMEASSISTANT_STOP

    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert not entry.runtime_data.running


@pytest.mark.parametrize(("off", "on"), [(0, 1), (False, True)])
async def test_on_off_with_integer_booleans(
    hass: HomeAssistant, lights: FakeLights, off, on
) -> None:
    """iOS writes booleans as 0 / 1: both forms must switch the light."""
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()

    hap_write(acc, {"On": off})
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1]["service"] == "turn_off"
    assert hass.states.get("light.bed").state == "off"

    hap_write(acc, {"On": on})
    await hass.async_block_till_done()
    assert lights.calls_for("light.bed")[-1]["service"] == "turn_on"
    assert hass.states.get("light.bed").state == "on"

    hap_write(acc, {"On": off, "Brightness": 40})
    await hass.async_block_till_done()
    assert hass.states.get("light.bed").state == "off"
    assert acc.adaptive_active  # turning off never disables Adaptive Lighting
