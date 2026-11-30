"""Device Intelligence and functions configuration screens."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest

from custom_components.adaptive_homekit.device_library import get_library
from custom_components.adaptive_homekit.hardware import UNKNOWN_MARK, Confidence

from .common import HUE_WHITE_AMBIANCE, FakeLights, setup_bridge
from .test_adaptive_brightness import ab
from .test_device_library import register, test_library  # noqa: F401 - autouse fixture

PARIS = ZoneInfo("Europe/Paris")


@pytest.fixture
async def entry(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 11, 30, 20, 0, tzinfo=PARIS))
    lights = FakeLights(hass)
    lights.register()
    register(hass, "light.desk", "zha", "IKEA of Sweden", "TRADFRI bulb E27 WS globe 806lm")
    register(hass, "light.hue", "hue", "Signify Netherlands B.V.", "Hue color lamp")
    for entity_id in ("light.desk", "light.hue"):
        lights.add(
            entity_id,
            HUE_WHITE_AMBIANCE,
            state="on",
            brightness=128,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    return await setup_bridge(hass, ["light.desk", "light.hue"], adaptive_brightness=ab())


async def _menu(hass, entry, *steps):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    for step in steps:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": step}
        )
    return result


async def _device(hass, entry, entity_id):
    result = await _menu(hass, entry, "devices", "device_list")
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"device": entity_id}
    )


async def test_device_list_and_detail(hass, entry) -> None:
    result = await _menu(hass, entry, "devices", "device_list")
    devices = result["description_placeholders"]["devices"]
    assert "✅ TRÅDFRI LED bulb E27 806 lm WS globe" in devices
    assert "806 lm (manufacturer documentation)" in devices
    assert "❓ ambiguous: 2 possible models" in devices  # Hue lamp without model id
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"device": "light.desk"}
    )
    details = result["description_placeholders"]["details"]
    assert "Luminous flux (lm): **806** · manufacturer documentation · [www.ikea.com]" in details
    assert "Integration: **zha** · reported by the device" in details
    assert "SECRET-SERIAL" not in str(result)  # serial numbers are never shown/stored


async def test_choose_validate_correct_and_mark_unknown(hass, entry) -> None:
    options_before = dict(entry.options)
    result = await _device(hass, entry, "light.hue")
    values = [o["value"] for o in result["data_schema"].schema["model"].config["options"]]
    assert values[:4] == ["__auto__", "__none__", "hue_lca001", "hue_lca003"]  # candidates first
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"model": "hue_lca003", "validated": True, "lumens": 780, "mark_unknown": ["watts"]},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    info = get_library(hass).hardware("light.hue")
    assert info.model.key == "hue_lca003" and info.validated
    assert info.profile.lumens == 780 and info.profile.confidence("lumens") is Confidence.USER
    assert info.profile.confidence("watts") is Confidence.UNKNOWN
    assert dict(entry.options) == options_before  # preferences untouched


async def test_unchanged_fields_create_no_correction(hass, entry) -> None:
    result = await _device(hass, entry, "light.desk")
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"model": "__auto__", "validated": True, "lumens": 806, "ct_min_k": 2202},
    )
    decision = get_library(hass).data["devices"]["light.desk"]
    assert decision.get("overrides", {}) == {}
    assert decision["validated"] is True


async def test_clear_corrections_and_no_model(hass, entry) -> None:
    library = get_library(hass)
    library.set_override("light.desk", "lumens", 500)
    library.set_override("light.desk", "watts", UNKNOWN_MARK)
    result = await _device(hass, entry, "light.desk")
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"model": "__none__", "validated": False, "clear_corrections": True}
    )
    info = library.hardware("light.desk")
    assert info.model is None and info.model_source == "user"
    assert info.profile.lumens is None  # not in the library and no correction


async def test_library_settings(hass, entry) -> None:
    result = await _menu(hass, entry, "devices", "device_settings")
    assert result["description_placeholders"]["models"] == "5"
    await hass.config_entries.options.async_configure(result["flow_id"], {"online": False})
    assert get_library(hass).online_enabled is False


async def test_functions_and_calibration(hass, entry) -> None:
    result = await _menu(hass, entry, "adaptive_brightness", "ab_functions")
    assert "Decorative lighting" in result["description_placeholders"]["functions"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"function_profile": "decorative"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "factor": 0.5,
            "enabled": "inherit",
            "on_turn_on": "inherit",
            "continuous": "inherit",
            "calibration": "inherit",
            "min_brightness": 10,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["adaptive_brightness"]["functions"]["decorative"] == {
        "factor": 0.5,
        "min_brightness": 10,
    }

    result = await _menu(hass, entry, "adaptive_brightness", "ab_lights")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"light": "light.desk"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "function": "decorative",
            "factor": 1,
            "calibration_factor": 1,
            "enabled": "inherit",
            "on_turn_on": "inherit",
            "continuous": "inherit",
            "calibration": "on",
            "reference_lumens": 806,
            "custom_curve": False,
        },
    )
    await hass.async_block_till_done()
    light = entry.options["adaptive_brightness"]["lights"]["light.desk"]
    assert light == {"function": "decorative", "calibration": True, "reference_lumens": 806}
    status = entry.runtime_data.accessories["light.desk"].brightness.status()
    assert status["function"] == "decorative" and status["sources"]["factor"] == "function"
    assert status["target"] == 25  # 50 % × 0.5 = 25 % of 806 lm on a 806 lm bulb
    assert status["estimated_lumens"] == 202
    assert status["level"] == "light"


async def test_global_calibration_fields(hass, entry) -> None:
    result = await _menu(hass, entry, "adaptive_brightness", "ab_global")
    schema_keys = {str(k) for k in result["data_schema"].schema}
    assert {"calibration", "reference_lumens"} <= schema_keys
