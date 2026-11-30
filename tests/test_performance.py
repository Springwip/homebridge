"""Scaling: work per Adaptive Brightness cycle must grow linearly with the lights."""

from __future__ import annotations

from datetime import datetime, timedelta
import time
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant, callback
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.adaptive_homekit import bridge as bridge_module, brightness_profiles

from .common import HUE_WHITE_AMBIANCE, FakeLights, setup_bridge
from .test_adaptive_brightness import ab


async def measure_cycle(hass: HomeAssistant, freezer, count: int, monkeypatch) -> dict:
    """One continuous cycle where every light needs a new brightness."""
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 12, 21, 15, 0, tzinfo=ZoneInfo("Europe/Paris")))
    lights = FakeLights(hass)
    lights.register()
    ids = [f"light.l{i}" for i in range(count)]
    for entity_id in ids:
        lights.add(
            entity_id,
            HUE_WHITE_AMBIANCE,
            state="on",
            brightness=20,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    config = ab(mode="solar", interval=60)
    await setup_bridge(hass, ids, adaptive_brightness=config)
    counters = {"resolve": 0, "writes": 0}
    original = brightness_profiles.resolve_profile

    def counting(*args, **kwargs):
        counters["resolve"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(bridge_module, "resolve_profile", counting)

    @callback
    def _count(event) -> None:
        if event.data["entity_id"].split(".")[0] in ("sensor", "binary_sensor", "switch"):
            counters["writes"] += 1

    hass.bus.async_listen("state_changed", _count)
    lights.calls.clear()
    start = time.process_time()
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass)
    for _ in range(4 * 10):  # the queue is served in 0.25 s slots, within 8 s
        freezer.tick(timedelta(seconds=0.25))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    counters["cpu_ms"] = (time.process_time() - start) * 1000
    counters["commands"] = len(lights.calls)
    return counters


async def test_cycle_scales_linearly(hass, freezer, monkeypatch) -> None:
    """Before the 0.9 refactor: 34 200 profile resolutions and 350 entity writes."""
    result = await measure_cycle(hass, freezer, 50, monkeypatch)
    print(f"\n50 lights: {result}")
    assert result["commands"] == 50
    assert result["resolve"] <= 50  # once per light, then cached
    assert result["writes"] <= 3 * 50  # own entities + coalesced summaries


async def test_caches_follow_rooms_and_hardware_decisions(hass, freezer) -> None:
    from homeassistant.helpers import area_registry as ar, entity_registry as er

    from custom_components.adaptive_homekit.device_library import get_library

    lights = FakeLights(hass)
    lights.register()
    er.async_get(hass).async_get_or_create("light", "test", "a", suggested_object_id="a")
    lights.add(
        "light.a",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=20,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    bedroom = ar.async_get(hass).async_create("Bedroom")
    config = ab(rooms={bedroom.id: {"max_brightness": 33}})
    entry = await setup_bridge(hass, ["light.a"], adaptive_brightness=config)
    bridge = entry.runtime_data
    assert bridge.brightness_profile("light.a").max_brightness == 100
    er.async_get(hass).async_update_entity("light.a", area_id=bedroom.id)
    await hass.async_block_till_done()
    assert bridge.light_area("light.a")[0] == bedroom.id  # registry change seen
    assert bridge.brightness_profile("light.a").max_brightness == 33
    library = get_library(hass)
    first = library.hardware("light.a")
    assert library.hardware("light.a") is first  # cached
    library.set_override("light.a", "lumens", 500)
    assert library.hardware("light.a").profile.lumens == 500  # decision seen
