"""Profile resolution: global → room → light, factors and limits."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from custom_components.adaptive_homekit.brightness_profiles import (
    LEVEL_GLOBAL,
    LEVEL_LIGHT,
    LEVEL_ROOM,
    PROFILE_DEFAULTS,
    default_config,
    engine_settings,
    resolve_profile,
)

TZ = ZoneInfo("Europe/Paris")
AT_22 = datetime(2026, 11, 30, 22, 0, tzinfo=TZ)
FLAT_40 = [["00:00", 40]]


def config(**parts):
    cfg = default_config()
    cfg["enabled"] = True
    cfg.update(parts)
    return cfg


def test_global_defaults_for_unconfigured_light() -> None:
    profile = resolve_profile(default_config(), "light.any", None)
    assert profile.level == LEVEL_GLOBAL
    assert profile.values == PROFILE_DEFAULTS
    assert set(profile.sources.values()) == {LEVEL_GLOBAL}
    assert profile.target(AT_22).final == 20  # default curve: 22:00 → 20 %


def test_room_profile_overrides_global() -> None:
    cfg = config(rooms={"living": {"curve": FLAT_40, "min_brightness": 25}})
    profile = resolve_profile(cfg, "light.ceiling", "living")
    assert profile.level == LEVEL_ROOM
    assert profile.sources["curve"] == LEVEL_ROOM
    assert profile.sources["transition"] == LEVEL_GLOBAL
    assert profile.target(AT_22).final == 40


def test_light_without_room_uses_global() -> None:
    cfg = config(rooms={"living": {"curve": FLAT_40}})
    assert resolve_profile(cfg, "light.hall", None).level == LEVEL_GLOBAL
    assert resolve_profile(cfg, "light.hall", "unknown_area").level == LEVEL_GLOBAL


def test_individual_has_priority() -> None:
    cfg = config(
        **{"global": {"transition": 120}},
        rooms={"bedroom": {"curve": FLAT_40, "transition": 60}},
        lights={"light.bed": {"transition": 10, "on_turn_on": False}},
    )
    profile = resolve_profile(cfg, "light.bed", "bedroom")
    assert profile.level == LEVEL_LIGHT
    assert profile["transition"] == 10 and profile.sources["transition"] == LEVEL_LIGHT
    assert profile["on_turn_on"] is False
    assert profile.sources["curve"] == LEVEL_ROOM  # inherited from the room
    other = resolve_profile(cfg, "light.lamp", "bedroom")
    assert other["transition"] == 60 and other["on_turn_on"] is True  # isolation


def test_changing_parent_never_overwrites_children() -> None:
    cfg = config(
        **{"global": {"curve": [["00:00", 80]], "min_brightness": 10}},
        rooms={"bedroom": {"curve": [["00:00", 5]]}},
        lights={"light.reading": {"max_brightness": 90}},
    )
    before = resolve_profile(cfg, "light.reading", "bedroom")
    cfg["global"] = {"curve": [["00:00", 60]], "min_brightness": 1, "max_brightness": 50}
    after = resolve_profile(cfg, "light.reading", "bedroom")
    assert after.curve == before.curve  # room curve kept
    assert after["max_brightness"] == 90  # individual value kept
    assert after["min_brightness"] == 1  # inherited value follows the parent


def test_none_values_inherit() -> None:
    cfg = config(rooms={"r": {"curve": None, "transition": None}})
    profile = resolve_profile(cfg, "light.x", "r")
    assert profile.level == LEVEL_GLOBAL


def test_factors_from_the_specification() -> None:
    lights = {
        "light.ceiling": {"factor": 1.0},
        "light.ambient": {"factor": 0.7},
        "light.strip": {"factor": 0.5},
        "light.reading": {"factor": 1.25},
    }
    cfg = config(rooms={"living": {"curve": FLAT_40}}, lights=lights)
    results = {e: resolve_profile(cfg, e, "living").target(AT_22).final for e in lights}
    assert results == {
        "light.ceiling": 40,
        "light.ambient": 28,
        "light.strip": 20,
        "light.reading": 50,
    }
    # factor 1.0 is not a customisation
    assert resolve_profile(cfg, "light.ceiling", "living").level == LEVEL_ROOM
    assert resolve_profile(cfg, "light.ambient", "living").level == LEVEL_LIGHT


def test_limits_applied_after_factor_once() -> None:
    cfg = config(
        rooms={"living": {"curve": FLAT_40, "min_brightness": 25, "max_brightness": 45}},
        lights={
            "light.strip": {"factor": 0.5},
            "light.reading": {"factor": 1.25},
            "light.desk": {"factor": 1.25, "max_brightness": 80},
        },
    )
    strip = resolve_profile(cfg, "light.strip", "living").target(AT_22)
    assert (strip.curve, strip.factored, strip.limited, strip.final) == (40, 20, 25, 25)
    reading = resolve_profile(cfg, "light.reading", "living").target(AT_22)
    assert (reading.factored, reading.final) == (50, 45)  # capped by the room max
    desk = resolve_profile(cfg, "light.desk", "living").target(AT_22)
    assert desk.final == 50  # its own max lets it go above the room max


def test_device_limits_never_zero_never_above_100() -> None:
    cfg = config(
        lights={"light.a": {"factor": 0.0}, "light.b": {"factor": 5, "max_brightness": 100}}
    )
    assert resolve_profile(cfg, "light.a", None).target(AT_22).final == 1
    assert resolve_profile(cfg, "light.b", None).target(AT_22).final == 100


def test_min_above_max_is_safe() -> None:
    cfg = config(**{"global": {"min_brightness": 60, "max_brightness": 30}})
    assert resolve_profile(cfg, "light.x", None).target(AT_22).final == 60


def test_invalid_stored_curve_falls_back_to_default() -> None:
    cfg = config(lights={"light.x": {"curve": [["99:99", 50]]}})
    assert resolve_profile(cfg, "light.x", None).target(AT_22).final == 20


def test_deterministic() -> None:
    cfg = config(
        rooms={"r": {"curve": [["06:00", 60], ["22:00", 20]]}}, lights={"light.x": {"factor": 0.8}}
    )
    values = {resolve_profile(cfg, "light.x", "r").target(AT_22).final for _ in range(50)}
    assert values == {16}


def test_engine_settings_defaults_and_overrides() -> None:
    assert engine_settings(default_config())["interval"] == 300
    cfg = config(**{"global": {"interval": 60, "threshold": None}})
    settings = engine_settings(cfg)
    assert settings["interval"] == 60 and settings["threshold"] == 2


def test_room_suggestions() -> None:
    from custom_components.adaptive_homekit.brightness_labels import suggested_minimum

    expected = {
        "Chambre": 5,
        "Bedroom 2": 5,
        "Salon": 25,
        "Living room": 25,
        "Entrée": 35,
        "Couloir": 25,
        "Salle à manger": 40,
        "Cuisine": 35,
        "Salle de bains": 20,
        "Bureau": 30,
        "Garage": None,
    }
    assert {name: suggested_minimum(name) for name in expected} == expected
