"""Light sensors (lux) in Adaptive Brightness: outdoor and indoor, fallbacks, forms."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, entity_registry as er
import pytest

from custom_components.adaptive_homekit.brightness_profiles import (
    BASE_SOLAR,
    Conditions,
    resolve_profile,
)
from custom_components.adaptive_homekit.lux_provider import (
    NOTE_EXPIRED,
    NOTE_INVALID,
    NOTE_NOT_YET,
    NOTE_UNAVAILABLE,
    SETTLE_SECONDS,
)
from custom_components.adaptive_homekit.options import brightness_config
from custom_components.adaptive_homekit.solar import (
    LUX_INDOOR,
    LUX_OUTDOOR,
    SOURCE_LUX,
    SOURCE_SUN,
    LuxReading,
    RoomExposure,
    daylight_from_lux,
    lux_daylight,
)

from .common import hap_write
from .test_adaptive_brightness import advance, brightness_calls, pct
from .test_solar_engine import _lamp, at, cfg, conditions, home, solar_ab, sun_at

__all__ = ["home"]  # fixture used by the tests below

LUX = {"unit_of_measurement": "lx", "device_class": "illuminance"}


# ------------------------------------------------------------------ pure


def test_lux_scale_is_logarithmic_from_dark_to_full_daylight() -> None:
    assert lux_daylight(0, 10_000) == 0 and lux_daylight(10, 10_000) == 0
    assert lux_daylight(10_000, 10_000) == 1 and lux_daylight(100_000, 10_000) == 1
    assert lux_daylight(316, 10_000) == pytest.approx(0.5, abs=0.01)  # one and a half decades
    values = [lux_daylight(lux, 300) for lux in (5, 20, 50, 100, 200, 300)]
    assert values == sorted(values) and values[0] == 0 and values[-1] == 1


def test_outdoor_sensor_keeps_the_room_windows_and_orientation() -> None:
    reading = LuxReading(10_000, "sensor.out", LUX_OUTDOOR)
    assert daylight_from_lux(reading).value == 1
    assert daylight_from_lux(reading, RoomExposure(windows=False)).value == 0
    north = RoomExposure(orientation=0.0)
    assert daylight_from_lux(reading, north, sun_at(40, 180)).value == pytest.approx(0.6)
    half = RoomExposure(sensitivity=0.5)
    assert daylight_from_lux(reading, half).value == pytest.approx(0.5)


def test_indoor_sensor_already_measures_the_room() -> None:
    reading = LuxReading(300, "sensor.room", LUX_INDOOR)
    room = RoomExposure(windows=False, orientation=0.0)
    estimate = daylight_from_lux(reading, room, sun_at(40, 180))
    assert estimate.value == 1 and estimate.source == SOURCE_LUX
    assert estimate.as_dict()["lux"] == 300 and estimate.as_dict()["placement"] == LUX_INDOOR


def test_placement_and_full_daylight_follow_where_the_sensor_is_set() -> None:
    config = cfg(
        **{
            "global": {"lux_sensor": "sensor.out"},
            "rooms": {
                "living": {"lux_sensor": "sensor.living", "lux_full_daylight": 500},
                "office": {"lux_sensor": "sensor.office", "lux_placement": "outdoor"},
                "hall": {},
            },
        }
    )
    house = resolve_profile(config, "", "hall")
    assert (house.lux_sensor, house.lux_placement, house.lux_full) == (
        "sensor.out",
        LUX_OUTDOOR,
        None,
    )
    living = resolve_profile(config, "", "living")
    assert (living.lux_sensor, living.lux_placement, living.lux_full) == (
        "sensor.living",
        LUX_INDOOR,
        500,
    )
    assert resolve_profile(config, "", "office").lux_placement == LUX_OUTDOOR
    assert resolve_profile(cfg(), "", None).lux_sensor is None


def test_measured_daylight_replaces_the_sun_estimate() -> None:
    profile = resolve_profile(cfg(), "light.x", None)
    noon = conditions(at(2026, 6, 21, 13))  # high summer sun: day level
    assert profile.target(noon).final == 40
    # a dark storm at noon still leaves about a hundred lux outdoors
    storm = profile.target(noon, lux=LuxReading(100, "sensor.out", LUX_OUTDOOR))
    assert storm.final == 70 and storm.daylight is not None
    assert storm.daylight.source == SOURCE_LUX
    bright = profile.target(noon, lux=LuxReading(20_000, "sensor.out", LUX_OUTDOOR))
    assert bright.final == 40
    # a note instead of a reading: the sun estimate, and the reason
    fallback = profile.target(noon, lux=NOTE_UNAVAILABLE)
    assert fallback.final == 40 and fallback.daylight.source == SOURCE_SUN
    assert NOTE_UNAVAILABLE in fallback.notes
    # sun data missing but a sensor: still solar
    dark = profile.target(Conditions(at(2026, 6, 21, 13)), lux=LuxReading(8, "s", LUX_OUTDOOR))
    assert dark.source == BASE_SOLAR and dark.final == 80  # nothing to check it against


# ------------------------------------------------------- Home Assistant


async def test_outdoor_sensor_drives_the_target(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 6, 21, 13))
    hass.states.async_set("sensor.out", "100", LUX)  # a storm darkens the sky
    _, acc = await _lamp(hass, lights, config=solar_ab(lux_sensor="sensor.out"))
    hap_write(acc, {"On": 1})
    await hass.async_block_till_done()
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 70
    trace = acc.brightness.status()["computation"]
    assert trace["daylight"]["source"] == SOURCE_LUX and trace["daylight"]["lux"] == 100

    hass.states.async_set("sensor.out", "25000", LUX)
    assert acc.brightness.status()["target"] == 40
    hass.states.async_set("sensor.out", "unavailable", LUX)
    status = acc.brightness.status()
    assert status["target"] == 40 and NOTE_UNAVAILABLE in status["computation"]["notes"]
    hass.states.async_set("sensor.out", "55", {"unit_of_measurement": "%"})
    assert NOTE_INVALID in acc.brightness.status()["computation"]["notes"]
    hass.states.async_remove("sensor.out")
    assert NOTE_UNAVAILABLE in acc.brightness.status()["computation"]["notes"]


async def test_continuous_mode_follows_the_outdoor_sensor(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 6, 21, 13))
    hass.states.async_set("sensor.out", "25000", LUX)
    await _lamp(
        hass,
        lights,
        state="on",
        brightness=round(255 * 0.6),
        config=solar_ab(lux_sensor="sensor.out"),
    )
    await advance(hass, freezer, 61)
    assert pct(hass, "light.lamp") == 40
    lights.calls.clear()
    await advance(hass, freezer, 61)
    assert brightness_calls(lights, "light.lamp") == []  # no change, no command
    hass.states.async_set("sensor.out", "100", LUX)  # a storm: dark
    await advance(hass, freezer, 61)
    assert pct(hass, "light.lamp") == 70


@pytest.fixture
async def room(hass: HomeAssistant, home):
    """The lamp in a living room with its own (indoor) light sensor."""
    freezer, lights = home
    freezer.move_to(at(2026, 6, 21, 13))
    area = ar.async_get(hass).async_create("Living room")
    er.async_get(hass).async_get_or_create("light", "test", "lamp", suggested_object_id="lamp")
    er.async_get(hass).async_update_entity("light.lamp", area_id=area.id)
    hass.states.async_set("sensor.living", "20", LUX)  # a dim room despite the sun
    config = solar_ab()
    config["rooms"] = {area.id: {"lux_sensor": "sensor.living"}}
    return freezer, lights, config


async def test_indoor_sensor_is_read_with_the_lights_off(hass: HomeAssistant, room) -> None:
    freezer, lights, config = room
    entry, acc = await _lamp(hass, lights, config=config)
    status = acc.brightness.status()
    assert status["computation"]["daylight"]["lux"] == 20
    assert status["computation"]["daylight"]["placement"] == LUX_INDOOR
    dim_room_target = status["target"]
    assert dim_room_target > 40  # the sun says day, the room says dim

    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp"}, blocking=True)
    await hass.async_block_till_done()
    assert pct(hass, "light.lamp") == dim_room_target
    # the sensor now sees the lamp itself: ignored while the lamp is on
    hass.states.async_set("sensor.living", "900", LUX)
    for _ in range(5):
        await advance(hass, freezer, 61)
    status = acc.brightness.status()
    assert status["computation"]["daylight"]["held"] is True
    assert status["computation"]["daylight"]["lux"] == 20
    assert pct(hass, "light.lamp") == dim_room_target  # no feedback loop

    # lamp off: the sensor still sees it fading, and is only read after settling
    await hass.services.async_call("light", "turn_off", {"entity_id": "light.lamp"}, blocking=True)
    await hass.async_block_till_done()
    assert acc.brightness.status()["computation"]["daylight"]["lux"] == 20
    hass.states.async_set("sensor.living", "300", LUX)  # real daylight now
    await advance(hass, freezer, SETTLE_SECONDS + 1)
    daylight = acc.brightness.status()["computation"]["daylight"]
    assert daylight["lux"] == 300 and daylight["held"] is False
    assert acc.brightness.status()["target"] == 40
    room_target = entry.runtime_data.lux.reading(
        entry.runtime_data.room_profile(acc.brightness.profile.area_id)
    )
    assert isinstance(room_target, LuxReading) and room_target.lux == 300


async def test_indoor_reading_expires_and_needs_the_lights_off(hass: HomeAssistant, room) -> None:
    freezer, lights, config = room
    _, acc = await _lamp(hass, lights, state="on", brightness=128, config=config)
    # on since start-up: never read with the lights off yet → the sun estimate
    status = acc.brightness.status()
    assert NOTE_NOT_YET in status["computation"]["notes"]
    assert status["computation"]["daylight"]["source"] == SOURCE_SUN

    await hass.services.async_call("light", "turn_off", {"entity_id": "light.lamp"}, blocking=True)
    await advance(hass, freezer, SETTLE_SECONDS + 1)
    assert acc.brightness.status()["computation"]["daylight"]["lux"] == 20
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp"}, blocking=True)
    await advance(hass, freezer, 3 * 3600)
    assert acc.brightness.status()["computation"]["daylight"]["held"] is True
    await advance(hass, freezer, 3600 + 60)  # more than four hours on
    status = acc.brightness.status()
    assert NOTE_EXPIRED in status["computation"]["notes"]
    assert status["computation"]["daylight"]["source"] == SOURCE_SUN


async def test_lux_settings_in_the_forms(hass: HomeAssistant, room) -> None:
    from .test_brightness_flow import _open

    _freezer, lights, config = room
    entry, _acc = await _lamp(hass, lights, config=config)
    area_id = next(iter(config["rooms"]))

    result = await _open(hass, entry, "ab_global")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"lux_sensor": "sensor.out", "lux_full_daylight": 20000}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    stored = brightness_config(entry.options)["global"]
    assert stored["lux_sensor"] == "sensor.out" and stored["lux_placement"] == "outdoor"
    assert stored["lux_full_daylight"] == 20000
    result = await _open(hass, entry, "ab_global")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    stored = brightness_config(entry.options)["global"]
    assert "lux_sensor" not in stored and "lux_full_daylight" not in stored  # cleared

    result = await _open(hass, entry, "ab_rooms")
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"room": area_id})
    assert result["step_id"] == "ab_room"
    assert "lx" in result["description_placeholders"]["target"]  # measured, in the trace
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"lux_sensor": "sensor.living", "lux_placement": "auto"}
    )
    room_cfg = brightness_config(entry.options)["rooms"][area_id]
    assert room_cfg["lux_sensor"] == "sensor.living" and "lux_placement" not in room_cfg
    profile = entry.runtime_data.room_profile(area_id)
    assert profile.lux_placement == LUX_INDOOR


async def test_no_sensor_changes_nothing(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 6, 21, 13))
    _, acc = await _lamp(hass, lights)
    trace = acc.brightness.status()["computation"]
    assert trace["daylight"]["source"] == SOURCE_SUN and "lux" not in trace["daylight"]
    assert acc.brightness.status()["target"] == 40


# ------------------------------------------------------- fusion with the sun


def test_a_kept_reading_follows_the_sun() -> None:
    from custom_components.adaptive_homekit.solar import follow_sun

    assert follow_sun(0.5, 0.8, 0.4) == pytest.approx(0.25)  # same share of the sun
    assert follow_sun(0.5, 0.8, 0.8) == 0.5  # nothing moved
    assert follow_sun(0.9, 0.5, 1.0) == 1  # never above full daylight
    assert follow_sun(0.05, 0.02, 0.3) == pytest.approx(0.33)  # near night: by difference
    assert follow_sun(0.05, 0.02, 0.0) == pytest.approx(0.03)


def test_no_daylight_after_dusk_whatever_the_sensor_says() -> None:
    from custom_components.adaptive_homekit.solar import NOTE_LUX_NIGHT

    night = sun_at(-20, 0)
    for placement in (LUX_OUTDOOR, LUX_INDOOR):
        estimate = daylight_from_lux(LuxReading(400, "s", placement), sun=night)
        assert estimate.value == 0 and NOTE_LUX_NIGHT in estimate.notes
    dusk = daylight_from_lux(LuxReading(400, "s", LUX_OUTDOOR), sun=sun_at(-3, 270))
    assert dusk.value > 0  # civil twilight: still daylight


def test_outdoor_darkness_under_a_high_sun_is_not_believed() -> None:
    from custom_components.adaptive_homekit.solar import NOTE_LUX_DARK_IN_DAY, lux_implausible

    covered = LuxReading(3, "sensor.out", LUX_OUTDOOR)
    assert lux_implausible(covered, sun_at(40)) == NOTE_LUX_DARK_IN_DAY
    assert lux_implausible(covered, sun_at(4)) is None  # low sun: can be that dark
    assert lux_implausible(LuxReading(3, "s", LUX_INDOOR), sun_at(40)) is None  # blinds
    profile = resolve_profile(cfg(), "light.x", None)
    noon = conditions(at(2026, 6, 21, 13))
    result = profile.target(noon, lux=covered)
    assert result.final == profile.target(noon).final  # the sun estimate
    assert result.daylight.source == SOURCE_SUN and NOTE_LUX_DARK_IN_DAY in result.notes


async def test_kept_indoor_reading_follows_the_sun_down(hass: HomeAssistant, home) -> None:
    from custom_components.adaptive_homekit.solar import NOTE_LUX_FOLLOWS_SUN

    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 14))  # winter afternoon, the sun going down
    area = ar.async_get(hass).async_create("Office")
    er.async_get(hass).async_get_or_create("light", "test", "lamp", suggested_object_id="lamp")
    er.async_get(hass).async_update_entity("light.lamp", area_id=area.id)
    hass.states.async_set("sensor.office", "120", LUX)
    config = solar_ab()
    config["rooms"] = {area.id: {"lux_sensor": "sensor.office"}}
    _, acc = await _lamp(hass, lights, config=config)
    measured = acc.brightness.status()["computation"]["daylight"]["value"]
    assert measured > 0
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp"}, blocking=True)
    hass.states.async_set("sensor.office", "800", LUX)  # the lamp itself: ignored
    seen = []
    for _ in range(8):  # 14:00 → 18:00 (sunset 16:56, civil dusk 17:35)
        await advance(hass, freezer, 30 * 60)
        computation = acc.brightness.status()["computation"]
        seen.append(computation["daylight"]["value"])
        assert computation["daylight"]["held"] is True
    assert NOTE_LUX_FOLLOWS_SUN in computation["daylight"]["notes"]
    assert seen == sorted(seen, reverse=True) and seen[0] < measured  # down with the sun
    assert seen[-1] == 0  # after dusk: no daylight
    assert pct(hass, "light.lamp") == 80  # evening level, without any new reading
