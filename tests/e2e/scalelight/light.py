"""Many lights answering with a latency, plus a monitor of the event loop.

Every ``reset`` seconds all lights are put back to 20 % (as a wall switch or
another app would, without context): Adaptive Brightness must bring every one
of them back to its target. The monitor writes ``.scale_stats.json``:

* event loop lag (max, 99th percentile) and number of asyncio tasks;
* per round: lights served, time until the last one, repeated commands, the
  highest number of commands running at the same time for one light.
"""

import asyncio
import json
from pathlib import Path
import random
import time

from homeassistant.components.light import ColorMode, LightEntity, LightEntityFeature

STATS: dict = {"lag_ms": [], "tasks_max": 0, "rounds": [], "calls": 0}


def _watch_slow_jobs():
    """Log any timer job taking more than 50 ms (the culprit of a loop lag)."""
    import logging

    from homeassistant.helpers import event

    original = event._run_async_call_action
    log = logging.getLogger(__name__)

    def timed(hass, job):
        start = time.perf_counter()
        try:
            return original(hass, job)
        finally:
            took = time.perf_counter() - start
            if took > 0.05:
                target = getattr(job.target, "__qualname__", repr(job.target))
                module = getattr(job.target, "__module__", "")
                log.warning("slow timer job %.0f ms: %s.%s", took * 1000, module, target)

    event._run_async_call_action = timed

    import gc

    started = {}

    def gc_timer(phase, info):
        if phase == "start":
            started["t"] = time.perf_counter()
        elif (took := time.perf_counter() - started.get("t", time.perf_counter())) > 0.05:
            log.warning("garbage collection gen %s: %.0f ms", info["generation"], took * 1000)

    gc.callbacks.append(gc_timer)


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    _watch_slow_jobs()
    count = int(config.get("count", 200))
    latency = float(config.get("latency_ms", 50)) / 1000
    slow = int(config.get("slow", 10))  # the first lights answer in 3 s
    lights = [ScaleLight(i, 3.0 if i < slow else latency) for i in range(count)]
    async_add_entities(lights)
    hass.async_create_background_task(_monitor(hass), "scale monitor")
    hass.async_create_background_task(
        _rounds(hass, lights, float(config.get("reset", 30))), "scale rounds"
    )


async def _monitor(hass):
    loop = asyncio.get_running_loop()
    path = Path(hass.config.path(".scale_stats.json"))
    last_write = time.monotonic()
    while True:
        start = loop.time()
        await asyncio.sleep(0.05)
        STATS["lag_ms"].append((loop.time() - start - 0.05) * 1000)
        STATS["tasks_max"] = max(STATS["tasks_max"], len(asyncio.all_tasks()))
        if time.monotonic() - last_write > 5:
            last_write = time.monotonic()
            lags = sorted(STATS["lag_ms"])
            out = {
                "lag_max_ms": round(lags[-1], 1),
                "lag_p99_ms": round(lags[int(len(lags) * 0.99)], 1),
                "tasks_max": STATS["tasks_max"],
                "calls": STATS["calls"],
                "rounds": STATS["rounds"],
            }
            await hass.async_add_executor_job(path.write_text, json.dumps(out))


async def _rounds(hass, lights, reset):
    await asyncio.sleep(20)  # bridges started, first cycles done
    STATS["lag_ms"].clear()  # the measure starts here, not during the startup
    STATS["tasks_max"] = 0
    while True:
        for light in lights:
            light.reset()
        start = time.monotonic()
        record = {"served": 0, "last_s": None, "repeats": 0, "concurrent_max": 0}
        STATS["rounds"].append(record)
        ScaleLight.round = (start, record)
        await asyncio.sleep(reset)


class ScaleLight(LightEntity):
    _attr_should_poll = False
    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_min_color_temp_kelvin = 2202
    _attr_max_color_temp_kelvin = 6535
    _attr_supported_features = LightEntityFeature.TRANSITION
    round: tuple | None = None

    def __init__(self, index, latency):
        self._attr_unique_id = f"scale_{index}"
        self._attr_name = f"Scale {index}"
        self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
        self._latency = latency
        self._attr_is_on = True
        self._attr_brightness = 51
        self._attr_color_temp_kelvin = 3000
        self._running = 0
        self._served_round = None

    def reset(self):
        self._attr_brightness = 51
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        STATS["calls"] += 1
        self._running += 1
        current = ScaleLight.round
        if current is not None:
            record = current[1]
            record["concurrent_max"] = max(record["concurrent_max"], self._running)
        try:
            await asyncio.sleep(self._latency * random.uniform(0.5, 1.5))
        finally:
            self._running -= 1
        self._attr_is_on = True
        if "brightness" in kwargs:
            self._attr_brightness = kwargs["brightness"]
        if "color_temp_kelvin" in kwargs:
            self._attr_color_temp_kelvin = kwargs["color_temp_kelvin"]
        self.async_write_ha_state()
        if current is not None and "brightness" in kwargs:
            start, record = current
            if self._served_round is record:
                record["repeats"] += 1
            else:
                self._served_round = record
                record["served"] += 1
                record["last_s"] = round(time.monotonic() - start, 2)

    async def async_turn_off(self, **kwargs):
        self._attr_is_on = False
        self.async_write_ha_state()
