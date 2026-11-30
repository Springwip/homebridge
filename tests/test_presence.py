"""Presence in Adaptive Brightness: an empty room dims its lights, never turns them off."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest

from custom_components.adaptive_homekit.brightness_profiles import (
    NOTE_VACANT,
    HardwareLimits,
    Vacancy,
    resolve_profile,
)
from custom_components.adaptive_homekit.options import brightness_config
from custom_components.adaptive_homekit.presence import vacancy

from .common import hap_write
from .test_adaptive_brightness import advance, brightness_calls, pct
from .test_scale import _ours
from .test_solar_engine import _lamp, at, cfg, conditions, home, solar_ab

__all__ = ["home"]  # fixture used by the tests below

MOTION = {"device_class": "motion"}


# ------------------------------------------------------------------ pure


def test_an_empty_room_caps_the_target_never_raises_it() -> None:
    profile = resolve_profile(cfg(), "light.x", None)
    evening = conditions(at(2026, 12, 21, 18))
    assert profile.target(evening).final == 80
    empty = Vacancy(dt_util.utcnow(), 20)
    capped = profile.target(evening, vacancy=empty)
    assert capped.final == 20 and capped.vacancy_level == 20 and NOTE_VACANT in capped.notes
    assert capped.as_dict()["vacancy_level"] == 20
    night = conditions(at(2026, 12, 22, 2))  # night level 10 %, already below
    assert profile.target(night, vacancy=empty).final == profile.target(night).final
    device = HardwareLimits(min_brightness_pct=30)
    assert profile.target(evening, device, vacancy=empty).final == 30  # device minimum


async def test_vacancy_is_safe_by_default(hass: HomeAssistant, freezer) -> None:
    freezer.move_to(at(2026, 12, 21, 18))
    assert vacancy(hass, None, "light.x", 10, 20) is None
    assert vacancy(hass, "binary_sensor.motion", "light.x", 10, 20) is None  # missing
    for state in ("unavailable", "unknown", "on"):
        hass.states.async_set("binary_sensor.motion", state, MOTION)
        freezer.tick(timedelta(hours=1))
        assert vacancy(hass, "binary_sensor.motion", "light.x", 10, 20) is None, state
    hass.states.async_set("binary_sensor.motion", "off", MOTION)
    freezer.tick(timedelta(minutes=9))
    assert vacancy(hass, "binary_sensor.motion", "light.x", 10, 20) is None
    freezer.tick(timedelta(minutes=2))
    empty = vacancy(hass, "binary_sensor.motion", "light.x", 10, 20)
    assert empty is not None and empty.level == 20
    hass.states.async_set("light.x", "on", {})  # turned on just now: not empty yet
    assert vacancy(hass, "binary_sensor.motion", "light.x", 10, 20) is None


# ------------------------------------------------------- Home Assistant


@pytest.fixture
async def office(hass: HomeAssistant, home):
    """A lamp in an office with a motion sensor, a winter evening (target 80 %)."""
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 18))
    area = ar.async_get(hass).async_create("Office")
    er.async_get(hass).async_get_or_create("light", "test", "lamp", suggested_object_id="lamp")
    er.async_get(hass).async_update_entity("light.lamp", area_id=area.id)
    hass.states.async_set("binary_sensor.office_motion", "on", MOTION)
    config = solar_ab(interval=3600)  # the presence timers act, not the hourly cycle
    config["rooms"] = {area.id: {"presence_sensor": "binary_sensor.office_motion"}}
    return freezer, lights, config, area.id


async def _on_at_target(hass, freezer, lights, config):
    entry, acc = await _lamp(hass, lights, state="on", brightness=round(255 * 0.8), config=config)
    await advance(hass, freezer, 1)
    lights.calls.clear()
    return entry, acc


async def test_empty_room_dims_then_comes_back_at_once(hass: HomeAssistant, office) -> None:
    freezer, lights, config, _area = office
    _entry, acc = await _on_at_target(hass, freezer, lights, config)
    assert acc.brightness.current_target_pct() == 80

    hass.states.async_set("binary_sensor.office_motion", "off", MOTION)  # nobody
    await advance(hass, freezer, 9 * 60)
    assert brightness_calls(lights, "light.lamp") == []  # not before the delay
    await advance(hass, freezer, 61)
    call = brightness_calls(lights, "light.lamp")[-1]
    assert call["brightness_pct"] == 20 and call["transition"] == 30  # the usual slow fade
    status = acc.brightness.status()
    assert status["room_empty"] and status["target"] == 20
    assert NOTE_VACANT in status["computation"]["notes"]
    assert acc.brightness.current_target_pct() == 20
    assert hass.states.get("light.lamp").state == "on"  # never turned off

    lights.calls.clear()
    hass.states.async_set("binary_sensor.office_motion", "on", MOTION)  # someone is back
    await hass.async_block_till_done()
    call = brightness_calls(lights, "light.lamp")[-1]
    assert call["brightness_pct"] == 80 and call["transition"] == 0.5  # at once, quickly
    lights.calls.clear()
    await advance(hass, freezer, 3601)
    assert brightness_calls(lights, "light.lamp") == []  # back in sync, nothing repeated


async def test_presence_works_without_continuous_adjustment(hass: HomeAssistant, office) -> None:
    freezer, lights, config, _area = office
    config["global"]["continuous"] = False
    await _on_at_target(hass, freezer, lights, config)
    hass.states.async_set("binary_sensor.office_motion", "off", MOTION)
    await advance(hass, freezer, 10 * 60 + 2)
    assert pct(hass, "light.lamp") == 20
    hass.states.async_set("binary_sensor.office_motion", "on", MOTION)
    await hass.async_block_till_done()
    assert pct(hass, "light.lamp") == 80


async def test_no_dimming_on_failure_or_after_a_manual_change(hass: HomeAssistant, office) -> None:
    freezer, lights, config, _area = office
    _entry, acc = await _on_at_target(hass, freezer, lights, config)
    hass.states.async_set("binary_sensor.office_motion", "unavailable", MOTION)
    await advance(hass, freezer, 3601)
    assert brightness_calls(lights, "light.lamp") == []  # a failure never dims

    hap_write(acc, {"Brightness": 65})  # the user sets the light in Apple Home
    await hass.async_block_till_done()
    assert acc.brightness.suspended
    lights.calls.clear()
    hass.states.async_set("binary_sensor.office_motion", "off", MOTION)
    await advance(hass, freezer, 30 * 60)
    assert brightness_calls(lights, "light.lamp") == []  # the user's choice is kept
    assert pct(hass, "light.lamp") == 65


async def test_turning_on_in_an_empty_room_is_not_capped(hass: HomeAssistant, office) -> None:
    freezer, lights, config, _area = office
    hass.states.async_set("binary_sensor.office_motion", "off", MOTION)
    freezer.tick(timedelta(hours=1))  # empty for an hour
    await _lamp(hass, lights, config=config)
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp"}, blocking=True)
    await hass.async_block_till_done()
    assert pct(hass, "light.lamp") == 80  # the sensor has not seen the person yet
    await advance(hass, freezer, 5 * 60)
    assert pct(hass, "light.lamp") == 80
    await advance(hass, freezer, 3600)  # nobody seen since: the next cycle dims it
    assert pct(hass, "light.lamp") == 20


async def test_unload_leaves_no_presence_timer(hass: HomeAssistant, office) -> None:
    freezer, lights, config, _area = office
    entry, _acc = await _on_at_target(hass, freezer, lights, config)
    hass.states.async_set("binary_sensor.office_motion", "off", MOTION)
    await hass.async_block_till_done()
    bridge = entry.runtime_data
    assert bridge._vacancy_timers  # waiting for the delay
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not bridge._vacancy_timers and bridge._presence_unsub is None
    pending = [
        handle
        for handle in hass.loop._scheduled
        if not handle.cancelled() and _ours(handle._callback, handle._args)
    ]
    assert pending == []
    lights.calls.clear()
    hass.states.async_set("binary_sensor.office_motion", "on", MOTION)
    await advance(hass, freezer, 3600)
    assert lights.calls == []


async def test_presence_settings_in_the_room_form(hass: HomeAssistant, office) -> None:
    from .test_brightness_flow import _open

    freezer, lights, config, area_id = office
    config["rooms"] = {}
    entry, acc = await _on_at_target(hass, freezer, lights, config)
    assert acc.brightness.status()["presence_sensor"] is None
    result = await _open(hass, entry, "ab_rooms")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"room": area_id})
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "presence_sensor": "binary_sensor.office_motion",
            "vacancy_delay": 5,
            "vacancy_brightness": 30,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    room = brightness_config(entry.options)["rooms"][area_id]
    assert room == {
        "presence_sensor": "binary_sensor.office_motion",
        "vacancy_delay": 5,
        "vacancy_brightness": 30,
    }
    # applied live: the new sensor is followed without a restart
    hass.states.async_set("binary_sensor.office_motion", "off", MOTION)
    await advance(hass, freezer, 5 * 60 + 2)
    assert pct(hass, "light.lamp") == 30
