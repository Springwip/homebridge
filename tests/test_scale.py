"""Large installations: 50, 100, 150 and 200 lights (reproducible benchmark).

A HomeKit bridge exposes at most 149 accessories, so 150 and 200 lights use two
bridges (100 + 50, 100 + 100), as a real installation must. Every scenario
runs on simulated time (no sleeps): results are deterministic and the CPU
figures are comparable from one run to the next.

``pytest tests/test_scale.py -s`` prints the table; the assertions are the
guarantees (no starvation, no lost command, bounded work, no leak).
"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta
import gc
import time
import tracemalloc
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.entity import Entity
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.adaptive_homekit import bridge as bridge_module

from .common import HUE_WHITE_AMBIANCE, FakeLights, setup_bridge
from .test_adaptive_brightness import ab

PARIS = ZoneInfo("Europe/Paris")
SIZES = {50: [50], 100: [100], 150: [100, 50], 200: [100, 100]}
INTERVAL = 10  # the shortest interval the options allow: the hardest case
STEP = 0.25
TRANSITION = 5  # shorter than a cycle: each cycle starts with no fade running


class Bench:
    """Counters shared by the scenarios."""

    def __init__(self, hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch) -> None:
        self.hass = hass
        self.resolve = 0
        self.writes = 0
        original_resolve = bridge_module.resolve_profile
        original_write = Entity._async_write_ha_state

        def resolve(*args: Any, **kwargs: Any) -> Any:
            self.resolve += 1
            return original_resolve(*args, **kwargs)

        def write(entity: Entity) -> None:
            self.writes += 1
            original_write(entity)

        monkeypatch.setattr(bridge_module, "resolve_profile", resolve)
        monkeypatch.setattr(Entity, "_async_write_ha_state", write)

    def reset(self) -> None:
        self.resolve = self.writes = 0

    def timers(self) -> int:
        """Timers of this integration waiting in the event loop."""
        return sum(
            1
            for handle in self.hass.loop._scheduled  # type: ignore[attr-defined]
            if not handle.cancelled() and _ours(handle._callback, handle._args)
        )


def _ours(func: Any, args: tuple[Any, ...] = (), depth: int = 0) -> bool:
    """Whether a scheduled callback (possibly wrapped) belongs to the integration."""
    if depth > 4:
        return False
    target = getattr(func, "target", None) or getattr(func, "func", None)
    module = getattr(getattr(func, "__func__", func), "__module__", "") or ""
    if "adaptive_homekit" in module or "adaptive_homekit" in repr(func):
        return True
    candidates = [*args, *getattr(func, "args", ())]
    if target is not None:
        candidates.append(target)
    return any(_ours(c, (), depth + 1) for c in candidates if callable(c) or hasattr(c, "target"))


async def build(hass: HomeAssistant, freezer, size: int, monkeypatch) -> tuple[FakeLights, list]:
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 12, 21, 15, 0, tzinfo=PARIS))
    lights = FakeLights(hass)
    lights.register()
    entries = []
    index = 0
    for number, count in enumerate(SIZES[size]):
        ids = [f"light.l{i}" for i in range(index, index + count)]
        index += count
        for entity_id in ids:
            lights.add(
                entity_id,
                HUE_WHITE_AMBIANCE,
                state="on",
                brightness=20,
                color_mode="color_temp",
                color_temp_kelvin=3000,
            )
        entries.append(
            await setup_bridge(
                hass,
                ids,
                entry_id=f"bridge{number}",
                port=21099 + number,
                adaptive_brightness=ab(mode="solar", interval=INTERVAL, transition=TRANSITION),
                # the benchmark resets the lights itself: not a manual change
                detect_external_changes=False,
            )
        )
    return lights, entries


async def advance(hass: HomeAssistant, freezer, seconds: float) -> None:
    for _ in range(round(seconds / STEP)):
        freezer.tick(timedelta(seconds=STEP))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def commanded(lights: FakeLights) -> Counter[str]:
    out: Counter[str] = Counter()
    for call in lights.calls:
        out[call.data["entity_id"]] += 1
    return out


async def cycle(hass, freezer, lights, bench, size, reset: bool = True) -> dict[str, Any]:
    """Every light is 20 % and the sun asks for more: one command each."""
    if reset:
        for i in range(size):
            lights.report(f"light.l{i}", "on", brightness=round(0.2 * 255))
        await hass.async_block_till_done()
    bench.reset()
    lights.calls.clear()
    cpu = time.process_time()
    first: float | None = None
    last = 0.0
    seen = 0
    peak_timers = 0
    elapsed = 0.0
    while elapsed < 3 * INTERVAL:
        freezer.tick(timedelta(seconds=STEP))
        elapsed += STEP
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        peak_timers = max(peak_timers, bench.timers())
        if len(lights.calls) > seen:
            seen = len(lights.calls)
            first = elapsed if first is None else first
            last = elapsed
    per_light = commanded(lights)
    return {
        "cpu_ms": round((time.process_time() - cpu) * 1000),
        "dispatch_s": round(last - (first or 0), 2),
        "commands": len(lights.calls),
        "lights_served": len(per_light),
        "duplicates": sum(n - 1 for n in per_light.values() if n > 1),
        "resolve": bench.resolve,
        "writes": bench.writes,
        "peak_timers": peak_timers,
    }


async def burst(hass, freezer, lights, bench, size) -> dict[str, Any]:
    """Every light changes at the same instant (scene, wall switch, power cut)."""
    bench.reset()
    lights.calls.clear()
    cpu = time.process_time()
    for i in range(size):
        lights.report(f"light.l{i}", "off")
    for i in range(size):
        lights.report(f"light.l{i}", "on", brightness=200)
    await hass.async_block_till_done()
    await advance(hass, freezer, 5)
    return {
        "cpu_ms": round((time.process_time() - cpu) * 1000),
        "commands": len(lights.calls),
        "lights_served": len(commanded(lights)),
        "writes": bench.writes,
    }


@pytest.mark.parametrize("size", list(SIZES))
async def test_large_installation(hass: HomeAssistant, freezer, monkeypatch, size: int) -> None:
    bench = Bench(hass, monkeypatch)
    cpu = time.process_time()
    lights, entries = await build(hass, freezer, size, monkeypatch)
    start_ms = round((time.process_time() - cpu) * 1000)
    await advance(hass, freezer, 20)  # restore stagger and first cycles

    results: dict[str, Any] = {"start_ms": start_ms}
    results["cycle"] = await cycle(hass, freezer, lights, bench, size)
    # the lights now sit at the target: the next cycles must send nothing
    results["steady"] = await cycle(hass, freezer, lights, bench, size, reset=False)
    # memory: traced from a warm-up (objects replaced during the measure must be
    # traced too), then ten cycles of a moving target must not keep anything
    tracemalloc.start()
    windows = []
    for _window in range(3):  # warm-up, then two measured windows
        gc.collect()
        baseline = tracemalloc.take_snapshot()
        for _ in range(10):
            freezer.tick(timedelta(minutes=17))
            await cycle(hass, freezer, lights, bench, size)
        gc.collect()
        windows.append(
            sum(
                stat.size_diff
                for stat in tracemalloc.take_snapshot().compare_to(baseline, "filename")
                if "adaptive_homekit" in str(stat.traceback)
            )
        )
    tracemalloc.stop()
    results["memory_growth_kb"] = [round(w / 1024, 1) for w in windows[1:]]
    results["burst"] = await burst(hass, freezer, lights, bench, size)

    for entry in entries:
        assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    results["timers_after_unload"] = bench.timers()
    print(f"\n{size} lights: {results}")

    assert results["cycle"]["lights_served"] == size  # no starvation
    assert results["cycle"]["commands"] == size  # one command each, none lost or repeated
    assert results["cycle"]["dispatch_s"] < INTERVAL  # done before the next cycle
    assert results["cycle"]["resolve"] <= size  # profiles cached between cycles
    assert results["steady"]["commands"] == 0
    assert results["burst"]["lights_served"] == size  # turned on → brightness applied
    # No growth with the cycles. What remains is bounded noise: the set of the
    # last 512 command contexts of each bridge is rebuilt from time to time (a
    # 32 kB table).
    assert max(results["memory_growth_kb"]) < 48 * len(SIZES[size])
    assert results["timers_after_unload"] == 0


async def test_slow_lights_do_not_pile_up(hass: HomeAssistant, freezer, monkeypatch) -> None:
    """Lights that answer slowly: commands are coalesced, never stacked."""
    lights, _entries = await build(hass, freezer, 50, monkeypatch)
    await advance(hass, freezer, 20)
    gate = asyncio.Event()
    running: Counter[str] = Counter()
    peak: Counter[str] = Counter()
    original = lights._turn_on

    async def slow(call: ServiceCall) -> None:
        entity_id = call.data["entity_id"]
        running[entity_id] += 1
        peak[entity_id] = max(peak[entity_id], running[entity_id])
        await gate.wait()
        running[entity_id] -= 1
        await original(call)

    hass.services.async_register("light", "turn_on", slow)
    lights.calls.clear()
    for _ in range(6):  # six cycles while every light hangs
        freezer.tick(timedelta(minutes=20))
        for _ in range(round(INTERVAL / STEP)):
            freezer.tick(timedelta(seconds=STEP))
            async_fire_time_changed(hass)
            await asyncio.sleep(0)
    assert max(peak.values()) == 1  # one command in flight per light
    gate.set()
    await hass.async_block_till_done()
    await advance(hass, freezer, 2 * INTERVAL)
    # every light ends at the target of *now*, sent after the slow one finished
    assert len(commanded(lights)) == 50


async def test_settings_change_during_dispatch(hass: HomeAssistant, freezer, monkeypatch) -> None:
    """A new cycle (here: settings edited) while the queue is served: no loss, no repeat."""
    lights, entries = await build(hass, freezer, 100, monkeypatch)
    await advance(hass, freezer, 20)
    bridge = entries[0].runtime_data
    for i in range(100):
        lights.report(f"light.l{i}", "on", brightness=round(0.2 * 255))
    await hass.async_block_till_done()
    lights.calls.clear()
    bridge._async_brightness_tick()
    await advance(hass, freezer, 2)  # part of the queue served
    served = len(lights.calls)
    assert 0 < served < 100
    bridge.async_brightness_config_changed()  # cycles again: keeps the order
    bridge.async_brightness_config_changed()
    await advance(hass, freezer, 10)
    per_light = commanded(lights)
    assert len(per_light) == 100 and max(per_light.values()) == 1


async def test_unload_during_dispatch_and_slow_commands(
    hass: HomeAssistant, freezer, monkeypatch
) -> None:
    """Unloaded mid-queue with commands hanging: nothing runs afterwards."""
    bench = Bench(hass, monkeypatch)
    lights, entries = await build(hass, freezer, 100, monkeypatch)
    await advance(hass, freezer, 20)
    gate = asyncio.Event()
    original = lights._turn_on

    async def slow(call: ServiceCall) -> None:
        await gate.wait()
        await original(call)

    hass.services.async_register("light", "turn_on", slow)
    for i in range(100):
        lights.report(f"light.l{i}", "on", brightness=round(0.2 * 255))
    await asyncio.sleep(0)
    bridge = entries[0].runtime_data
    bridge._async_brightness_tick()
    for _ in range(8):
        freezer.tick(timedelta(seconds=STEP))
        async_fire_time_changed(hass)
        await asyncio.sleep(0)
    assert bridge._brightness_queue  # still serving
    assert await hass.config_entries.async_unload(entries[0].entry_id)
    assert not bridge._brightness_queue and bench.timers() == 0
    lights.calls.clear()
    gate.set()  # the hanging commands finally complete
    await hass.async_block_till_done()
    await advance(hass, freezer, 30)
    assert len(lights.calls) <= 8 * 4  # only those already sent, nothing deferred
    assert bench.timers() == 0


async def test_user_command_is_never_held_by_a_slow_automatic_one(
    hass: HomeAssistant, freezer, monkeypatch
) -> None:
    from .common import hap_write

    lights, entries = await build(hass, freezer, 50, monkeypatch)
    await advance(hass, freezer, 20)
    bridge = entries[0].runtime_data
    accessory = bridge.accessories["light.l0"]
    gate = asyncio.Event()
    original = lights._turn_on
    seen: list[dict] = []

    async def slow(call: ServiceCall) -> None:
        seen.append(dict(call.data))
        if "transition" in call.data and call.data.get("transition") == TRANSITION:
            await gate.wait()  # automatic commands hang
        await original(call)

    hass.services.async_register("light", "turn_on", slow)
    lights.report("light.l0", "on", brightness=round(0.2 * 255))
    await asyncio.sleep(0)
    bridge._async_brightness_tick()
    await asyncio.sleep(0)
    assert accessory.automatic_busy()
    hap_write(accessory, {"Brightness": 70})  # the user, from the Home app
    await asyncio.sleep(0)
    assert seen[-1]["brightness_pct"] == 70  # sent at once
    gate.set()
    await hass.async_block_till_done()
    await advance(hass, freezer, 2 * INTERVAL)
    # the user's change suspends Adaptive Brightness: nothing overrides it
    assert hass.states.get("light.l0").attributes["brightness"] == round(0.7 * 255)
