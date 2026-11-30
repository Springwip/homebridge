"""Options layout 1.4: one section per light, migration, live vs reload."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.adaptive_homekit.brightness_profiles import default_config
from custom_components.adaptive_homekit.options import (
    all_homekit_light_settings,
    brightness_config,
    homekit_light_settings,
    migrate_to_1_4,
    needs_reload,
    with_brightness_config,
    with_homekit_light_settings,
)

from .common import HUE_WHITE_AMBIANCE, FakeLights, setup_bridge
from .test_adaptive_brightness import ab

OLD = {
    "entities": ["light.a", "light.b"],
    "transition": 1,
    "light_settings": {"light.a": {"min_kelvin": 2700, "adaptive_lighting": True}},
    "adaptive_brightness": {
        **default_config(),
        "enabled": True,
        "rooms": {"living": {"min_brightness": 20}},
        "lights": {
            "light.a": {"function": "reading", "factor": 0.8},
            "light.b": {"area_id": "living"},
        },
    },
}


def test_migration_merges_both_stores_without_loss() -> None:
    new = migrate_to_1_4(OLD)
    assert new["lights"] == {
        "light.a": {
            "min_kelvin": 2700,
            "adaptive_lighting": True,
            "function": "reading",
            "factor": 0.8,
        },
        "light.b": {"area_id": "living"},
    }
    assert "light_settings" not in new and "lights" not in new["adaptive_brightness"]
    assert new["adaptive_brightness"]["rooms"] == {"living": {"min_brightness": 20}}
    assert new["transition"] == 1 and OLD["light_settings"]  # input untouched
    assert migrate_to_1_4(new) == new  # idempotent


def test_views_and_writes_keep_the_other_engine_settings() -> None:
    options = migrate_to_1_4(OLD)
    assert homekit_light_settings(options, "light.a") == {
        "min_kelvin": 2700,
        "adaptive_lighting": True,
    }
    assert all_homekit_light_settings(options) == {
        "light.a": homekit_light_settings(options, "light.a")
    }
    config = brightness_config(options)
    assert config["lights"]["light.a"] == {"function": "reading", "factor": 0.8}

    config["lights"]["light.a"] = {"factor": 0.5}  # brightness edit
    options = with_brightness_config(options, config)
    assert options["lights"]["light.a"] == {
        "min_kelvin": 2700,
        "adaptive_lighting": True,
        "factor": 0.5,
    }

    options = with_homekit_light_settings(
        options, {"light.a": {"max_kelvin": 5000}}
    )  # HomeKit edit
    assert options["lights"]["light.a"] == {"max_kelvin": 5000, "factor": 0.5}
    options = with_brightness_config(options, {**brightness_config(options), "lights": {}})
    assert options["lights"] == {"light.a": {"max_kelvin": 5000}}  # empty lights dropped


def test_only_homekit_changes_restart_the_server() -> None:
    options = migrate_to_1_4(OLD)
    config = brightness_config(options)
    config["lights"]["light.b"] = {"factor": 0.3}
    assert not needs_reload(options, with_brightness_config(options, config))
    assert needs_reload(
        options, with_homekit_light_settings(options, {"light.b": {"min_kelvin": 3000}})
    )
    assert needs_reload(options, {**options, "transition": 2})


async def test_brightness_light_edit_is_applied_live(hass: HomeAssistant) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add(
        "light.a",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(
        hass,
        ["light.a"],
        light_settings={"light.a": {"min_kelvin": 2700}},
        adaptive_brightness=ab(),
    )
    bridge = entry.runtime_data
    assert entry.minor_version == 4 and bridge.light_settings("light.a") == {"min_kelvin": 2700}
    config = brightness_config(entry.options)
    config["lights"]["light.a"] = {"factor": 0.5}
    hass.config_entries.async_update_entry(
        entry, options=with_brightness_config(entry.options, config)
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is bridge  # not reloaded: HomeKit stays connected
    assert bridge.brightness_profile("light.a").factor == 0.5
    assert bridge.accessories["light.a"].caps.min_kelvin == 2700  # HomeKit setting kept
