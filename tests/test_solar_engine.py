"""Solar Adaptive Brightness: sun, seasons, rooms, functions, modes."""

from __future__ import annotations

from datetime import datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er
import pytest

from custom_components.adaptive_homekit.brightness_profiles import (
    BASE_FALLBACK,
    BASE_SOLAR,
    NOTE_FALLBACK,
    NOTE_FUNCTION_FLOOR,
    Conditions,
    default_config,
    migrate_config,
    night_weight,
    resolve_profile,
)
from custom_components.adaptive_homekit.solar import (
    NOTE_NO_WINDOWS,
    PHASE_DAY,
    PHASE_LOW_SUN,
    PHASE_NIGHT,
    PHASE_TWILIGHT,
    RoomExposure,
    SunPosition,
    compute_events,
    compute_position,
    elevation_daylight,
    estimate_daylight,
    observer,
)
from custom_components.adaptive_homekit.status import room_status

from .common import HUE_WHITE_AMBIANCE, FakeLights, hap_write, setup_bridge
from .test_adaptive_brightness import advance, brightness_calls, pct

PARIS_TZ = ZoneInfo("Europe/Paris")
PARIS = observer(48.8566, 2.3522, 35)


def at(year, month, day, hour, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=PARIS_TZ)


def conditions(when: datetime) -> Conditions:
    sun = compute_position(PARIS, when)
    return Conditions(when, sun)


def sun_at(elevation: float, azimuth: float = 180.0) -> SunPosition:
    return SunPosition(elevation, azimuth, "computed")


def cfg(**parts) -> dict:
    config = default_config()
    config["enabled"] = True
    for key, value in parts.items():
        config[key] = value
    return config


def target(config, when, entity_id="light.x", area=None, sun=None):
    profile = resolve_profile(config, entity_id, area)
    cond = Conditions(when, sun) if sun else conditions(when)
    return profile.target(cond)


# ----------------------------------------------------------- astronomy


def test_seasons_short_and_long_days() -> None:
    winter = compute_events(PARIS, at(2026, 12, 21, 0).date(), PARIS_TZ)
    summer = compute_events(PARIS, at(2026, 6, 21, 0).date(), PARIS_TZ)
    winter_day = winter.sunset - winter.sunrise
    summer_day = summer.sunset - summer.sunrise
    assert timedelta(hours=8) < winter_day < timedelta(hours=8, minutes=30)
    assert timedelta(hours=16) < summer_day < timedelta(hours=16, minutes=30)
    assert winter.dawn < winter.sunrise < winter.noon < winter.sunset < winter.dusk
    # Winter noon sun stays low (≈ 18°), summer noon sun is high (≈ 64°).
    assert compute_position(PARIS, winter.noon).elevation < 19
    assert compute_position(PARIS, summer.noon).elevation > 60


def test_polar_night_has_no_sunrise_but_engine_works() -> None:
    tromso = observer(69.65, 18.96)
    events = compute_events(tromso, at(2026, 12, 21, 0).date(), ZoneInfo("Europe/Oslo"))
    assert events.sunrise is None and events.sunset is None and events.noon is not None
    when = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("Europe/Oslo"))
    sun = compute_position(tromso, when)
    result = resolve_profile(cfg(), "l", None).target(Conditions(when, sun))
    assert result.source == BASE_SOLAR and result.final >= 75  # dark all day: evening level


def test_dst_change_uses_the_wall_clock() -> None:
    # 29 March 2026, clocks go forward at 02:00: the night schedule follows the clock.
    before = night_weight(at(2026, 3, 29, 1, 30), "22:30", "06:30", 60)
    after = night_weight(at(2026, 3, 29, 6, 45), "22:30", "06:30", 60)
    assert before == 1.0 and 0 < after < 1
    # Sun positions are computed in UTC: no jump across the change.
    first = compute_position(PARIS, datetime(2026, 3, 29, 0, 55, tzinfo=ZoneInfo("UTC")))
    second = compute_position(PARIS, datetime(2026, 3, 29, 1, 5, tzinfo=ZoneInfo("UTC")))
    assert abs(first.elevation - second.elevation) < 3


def test_phases_by_elevation() -> None:
    assert sun_at(-20).phase == PHASE_NIGHT
    assert sun_at(-4).phase == PHASE_TWILIGHT
    assert sun_at(10).phase == PHASE_LOW_SUN
    assert sun_at(45).phase == PHASE_DAY


# --------------------------------------------------------- daylight model


def test_daylight_is_progressive_not_binary() -> None:
    values = [elevation_daylight(e) for e in (-12, -6, -3, 0, 5, 15, 30, 60)]
    assert values[0] == values[1] == 0.0  # night and civil dusk: no daylight
    assert all(a < b for a, b in pairwise(values[1:7]))
    assert 0 < values[2] < 0.05  # twilight: starts gently
    assert values[-2] == values[-1] == 1.0


def test_target_rises_as_the_sun_goes_down() -> None:
    config = cfg()
    evening = at(2026, 6, 21, 18)  # before the night hours
    finals = [target(config, evening, sun=sun_at(e)).final for e in (40, 20, 10, 3, 0, -3, -6)]
    assert finals == sorted(finals)  # monotonic
    assert finals[0] == 40 and finals[-1] == 80  # day level → evening level
    assert len(set(finals)) >= 6  # progressive, no jump at sunset


def test_summer_and_winter_same_clock_time() -> None:
    config = cfg()
    winter, summer = target(config, at(2026, 12, 21, 13)), target(config, at(2026, 6, 21, 13))
    assert winter.final > summer.final  # low winter sun: more artificial light
    assert summer.final == 40 and 48 <= winter.final <= 54


def test_sunrise_sunset_twilight_and_night_in_winter() -> None:
    config = cfg()
    events = compute_events(PARIS, at(2026, 12, 21, 0).date(), PARIS_TZ)
    noon = target(config, events.noon).final
    sunset = target(config, events.sunset).final
    dusk = target(config, events.dusk).final
    assert noon < sunset < dusk == 80  # brighter as daylight fades, evening level at dusk
    assert target(config, at(2026, 12, 21, 23, 30)).final == 10  # night
    ramp = target(config, at(2026, 12, 21, 22, 0))
    assert 10 < ramp.final < 80 and ramp.night_weight == pytest.approx(0.5)


def test_night_hours_wrap_midnight() -> None:
    assert night_weight(at(2026, 1, 1, 3), "22:30", "06:30", 60) == 1.0
    assert night_weight(at(2026, 1, 1, 12), "22:30", "06:30", 60) == 0.0
    assert night_weight(at(2026, 1, 1, 7, 30), "22:30", "06:30", 60) == 0.0
    assert night_weight(at(2026, 1, 1, 15), "13:00", "14:00", 30) == 0.0  # nap


# ------------------------------------------------------ room orientation


def test_orientation_and_exposure() -> None:
    noon_south = sun_at(30, 180)
    south = estimate_daylight(noon_south, RoomExposure.from_config(True, "s", None, None))
    north = estimate_daylight(noon_south, RoomExposure.from_config(True, "n", None, None))
    shaded = estimate_daylight(noon_south, RoomExposure.from_config(True, "s", "shaded", None))
    unknown = estimate_daylight(noon_south, RoomExposure())
    assert south.value == unknown.value == 1.0
    assert north.value == pytest.approx(0.6)  # diffuse light only
    assert north.value < shaded.value < south.value
    # Evening sun in the west lights a west room, not an east one.
    west_sun = sun_at(8, 270)
    west = estimate_daylight(west_sun, RoomExposure.from_config(True, "w", None, None))
    east = estimate_daylight(west_sun, RoomExposure.from_config(True, "e", None, None))
    assert west.value > east.value


def test_rooms_with_different_orientations_get_different_targets() -> None:
    config = cfg(
        rooms={
            "south": {"orientation": "s"},
            "north": {"orientation": "n"},
            "cellar": {"windows": False},
            "dim": {"daylight_sensitivity": 0},
        }
    )
    when, sun = at(2026, 6, 21, 13), sun_at(30, 180)
    south = target(config, when, area="south", sun=sun).final
    north = target(config, when, area="north", sun=sun).final
    cellar = target(config, when, area="cellar", sun=sun)
    assert south == 40 < north < 80
    assert cellar.final == 80 and NOTE_NO_WINDOWS in cellar.daylight.notes
    assert target(config, when, area="dim", sun=sun).final == 80


# ----------------------------------------------------- functions & rooms


def test_functional_profiles_differ() -> None:
    lights = {
        f"light.{name}": {"function": name}
        for name in ("main", "ambient", "decorative", "reading", "work", "functional")
    }
    config = cfg(lights=lights)
    evening, noon, night = at(2026, 12, 21, 19), at(2026, 6, 21, 13), at(2026, 12, 21, 23, 30)
    results = {
        name: [target(config, when, f"light.{name}").final for when in (evening, noon, night)]
        for name in ("main", "ambient", "decorative", "reading", "work", "functional")
    }
    assert results["main"] == [80, 40, 10]
    assert results["ambient"][0] == 56 and results["ambient"][0] < results["main"][0]
    assert max(results["decorative"]) <= 35  # stays low, day and evening
    assert results["reading"][2] == 80  # keeps the evening level at night
    assert results["reading"][1] >= 60 and results["work"][1] >= 60  # floor of their use
    assert results["functional"][2] == 40  # enough light to be useful at night
    assert len({tuple(r) for r in results.values()}) == len(results)  # no identical curve


def test_main_and_ambient_in_the_same_room() -> None:
    config = cfg(
        rooms={"bedroom": {"evening_brightness": 50, "night_brightness": 5}},
        lights={"light.ceiling": {"function": "main"}, "light.lamp": {"function": "ambient"}},
    )
    for when in (at(2026, 12, 21, 19), at(2026, 12, 21, 23, 30)):
        main = target(config, when, "light.ceiling", "bedroom")
        ambient = target(config, when, "light.lamp", "bedroom")
        assert ambient.final < main.final
    assert target(config, at(2026, 12, 21, 23, 30), "light.ceiling", "bedroom").final == 5
    # The room's needs (evening 50 %) apply to both: the function only modulates them.
    assert target(config, at(2026, 12, 21, 19), "light.ceiling", "bedroom").final == 50
    assert target(config, at(2026, 12, 21, 19), "light.lamp", "bedroom").final == 35


def test_reading_floor_wins_over_a_dim_room_without_changing_the_room() -> None:
    config = cfg(
        rooms={"bedroom": {"max_brightness": 40}},
        lights={"light.read": {"function": "reading"}, "light.ceiling": {}},
    )
    reading = target(config, at(2026, 12, 21, 19), "light.read", "bedroom")
    assert reading.final == 60 and NOTE_FUNCTION_FLOOR in reading.notes
    assert target(config, at(2026, 12, 21, 19), "light.ceiling", "bedroom").final == 40


def test_factor_and_limits_applied_once() -> None:
    config = cfg(
        functions={"ambient": {"factor": 0.5}},
        lights={
            "light.a": {"function": "ambient"},
            "light.b": {"function": "ambient", "factor": 0.9},
        },
    )
    a = target(config, at(2026, 12, 21, 19), "light.a")
    b = target(config, at(2026, 12, 21, 19), "light.b")
    assert (a.base, a.factor, a.final) == (80, 0.5, 40)
    assert (b.factor, b.final) == (0.9, 70)  # light factor replaces, capped by ambient max 70


def test_individual_levels_override_the_room() -> None:
    config = cfg(
        rooms={"living": {"evening_brightness": 60}},
        lights={"light.x": {"evening_brightness": 90}},
    )
    profile = resolve_profile(config, "light.x", "living")
    assert profile.sources["evening_brightness"] == "light"
    assert target(config, at(2026, 12, 21, 19), "light.x", "living").final == 90


# ------------------------------------------------------- fallback, migration


def test_fallback_to_hourly_curve_without_sun_data() -> None:
    config = cfg(**{"global": {"curve": [["00:00", 33]]}})
    result = resolve_profile(config, "l", None).target(Conditions(at(2026, 12, 21, 13), None))
    assert result.source == BASE_FALLBACK and result.final == 33
    assert NOTE_FALLBACK in result.notes


def test_curve_mode_ignores_the_sun() -> None:
    config = cfg(**{"global": {"mode": "curve", "curve": [["00:00", 33]]}})
    assert target(config, at(2026, 6, 21, 13)).final == 33


def test_migration_keeps_explicit_curves_and_renames_functions() -> None:
    old = {
        "enabled": True,
        "global": {"curve": [["00:00", 50]]},
        "rooms": {"bedroom": {"curve": [["00:00", 20]]}, "kitchen": {"min_brightness": 30}},
        "functions": {"ceiling": {"factor": 1.2}, "led_strip": {"factor": 0.4}},
        "lights": {"light.a": {"function": "ceiling"}, "light.b": {"function": "led_strip"}},
    }
    new = migrate_config(old)
    assert "mode" not in new["global"]  # global → solar (its curve becomes the fallback)
    assert new["rooms"]["bedroom"]["mode"] == "curve"  # explicit choice kept
    assert "mode" not in new["rooms"]["kitchen"]
    assert new["functions"] == {"main": {"factor": 1.2}, "decorative": {"factor": 0.4}}
    assert new["lights"]["light.a"]["function"] == "main"
    assert old["functions"] == {"ceiling": {"factor": 1.2}, "led_strip": {"factor": 0.4}}
    assert target(new, at(2026, 6, 21, 13), area="bedroom").final == 20


# ------------------------------------------------ Home Assistant: modes


@pytest.fixture
async def home(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    await hass.config.async_set_time_zone("Europe/Paris")
    hass.config.latitude, hass.config.longitude, hass.config.elevation = 48.8566, 2.3522, 35
    lights = FakeLights(hass)
    lights.register()
    return freezer, lights


def solar_ab(**global_settings) -> dict:
    config = default_config()
    config["enabled"] = True
    config["global"] = {"interval": 60, "transition": 30, **global_settings}
    return config


async def _lamp(hass, lights, state="off", brightness=128, config=None, function=None):
    lights.add(
        "light.lamp",
        HUE_WHITE_AMBIANCE,
        state=state,
        brightness=brightness,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    config = config or solar_ab()
    if function:
        config["lights"] = {"light.lamp": {"function": function}}
    entry = await setup_bridge(hass, ["light.lamp"], adaptive_brightness=config)
    return entry, entry.runtime_data.accessories["light.lamp"]


async def test_turn_on_mode_uses_the_sun(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 6, 21, 13))
    _, acc = await _lamp(hass, lights)
    hap_write(acc, {"On": 1})
    await hass.async_block_till_done()
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 40  # high sun
    status = acc.brightness.status()
    assert status["base_source"] == "solar" and status["sun_source"] == "computed"
    assert status["sun_elevation"] > 60


async def test_turn_on_after_sunset_in_winter(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 18))
    await _lamp(hass, lights, function="reading")
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp"}, blocking=True)
    await hass.async_block_till_done()
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 80


async def test_continuous_mode_follows_the_sun_down(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 15, 30))  # low winter sun, going down
    _, acc = await _lamp(hass, lights, state="on", brightness=round(255 * 0.6))
    seen = []
    for _ in range(30):  # 15:30 → 18:00
        await advance(hass, freezer, 300)
        seen.append(pct(hass, "light.lamp"))
    assert seen == sorted(seen)  # only goes up while the sun sets
    assert seen[-1] >= 80 - 2 and seen[0] < 70  # within the 2 % threshold of the evening level
    assert not acc.brightness.suspended


async def test_manual_change_suspends_solar_control(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 15, 30))
    _, acc = await _lamp(hass, lights, state="on", brightness=128)
    hap_write(acc, {"Brightness": 15})  # the user dims the light in Apple Home
    await hass.async_block_till_done()
    assert acc.brightness.suspended
    lights.calls.clear()
    for _ in range(12):
        await advance(hass, freezer, 300)
    assert brightness_calls(lights, "light.lamp") == []  # never takes control back
    assert pct(hass, "light.lamp") == 15


async def test_sun_entity_has_priority(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 13))
    hass.states.async_set("sun.sun", "above_horizon", {"elevation": 50.0, "azimuth": 180.0})
    _, acc = await _lamp(hass, lights)
    status = acc.brightness.status()
    assert status["sun_source"] == "sun_entity" and status["sun_elevation"] == 50.0
    assert status["target"] == 40  # full daylight according to the Sun integration


async def test_sun_entity_only_falls_back_to_the_curve(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 13))
    config = solar_ab(sun_source="sun_entity", curve=[["00:00", 33]])
    _, acc = await _lamp(hass, lights, config=config)
    status = acc.brightness.status()
    assert status["base_source"] == "curve_fallback" and status["target"] == 33
    hass.states.async_set("sun.sun", "below_horizon", {"elevation": -20.0, "azimuth": 300.0})
    assert acc.brightness.status()["target"] == 80  # sun back: solar again


async def test_transparency_attributes(hass: HomeAssistant, home) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 13))
    area = ar.async_get(hass).async_create("Office")
    er.async_get(hass).async_get_or_create("light", "test", "lamp", suggested_object_id="lamp")
    er.async_get(hass).async_update_entity("light.lamp", area_id=area.id)
    config = solar_ab()
    config["rooms"] = {area.id: {"orientation": "s"}}
    entry, acc = await _lamp(hass, lights, config=config, function="work")
    status = acc.brightness.status()
    trace = status["computation"]
    assert trace["sun_elevation"] is not None and trace["daylight"]["orientation_factor"] > 0
    assert trace["limits"] == [60.0, 100.0] and trace["final"] == status["target"]
    assert status["profiles"]["function"]["name"] == "work"
    assert status["profiles"]["room"]["orientation"] == "s"
    room = room_status(entry.runtime_data, area.id)
    assert room["source"] == "solar" and room["sun_elevation"] is not None


async def test_light_form_explains_the_computation(hass: HomeAssistant, home, hass_client) -> None:
    freezer, lights = home
    freezer.move_to(at(2026, 12, 21, 13))
    entry, _acc = await _lamp(hass, lights, function="ambient")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    for step in ("adaptive_brightness", "ab_lights"):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": step}
        )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"light": "light.lamp"}
    )
    placeholders = result["description_placeholders"]
    assert placeholders["function"] == "Ambient lighting"
    assert "sun" in placeholders["target"] and "daylight" in placeholders["target"]
    assert "Sun:" in placeholders["sun"] and "sunrise 08:" in placeholders["sun"]
    url = placeholders["chart"].split("(", 1)[1].split(")", 1)[0]
    assert "&sun=" in url and "smooth=1" in url
    client = await hass_client()
    response = await client.get(url)
    assert response.status == 200
    body = await response.text()
    assert body.startswith("<svg") and 'stroke-dasharray="3 3"' in body  # sun line
