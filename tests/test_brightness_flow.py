"""Adaptive Brightness configuration UI, curve chart and entities."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import parse_qs, unquote, urlparse
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, entity_registry as er
import pytest

from custom_components.adaptive_homekit.const import DOMAIN
from custom_components.adaptive_homekit.options import brightness_config, with_brightness_config

from .common import HUE_WHITE_AMBIANCE, ON_OFF, FakeLights, entity_id_of, setup_bridge
from .test_adaptive_brightness import ab

PARIS = ZoneInfo("Europe/Paris")


@pytest.fixture
async def entry(hass: HomeAssistant, freezer: FrozenDateTimeFactory):
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 11, 30, 20, 0, tzinfo=PARIS))
    lights = FakeLights(hass)
    lights.register()
    area = ar.async_get(hass).async_create("Living room")
    er.async_get(hass).async_get_or_create("light", "test", "x", suggested_object_id="sofa")
    er.async_get(hass).async_update_entity("light.sofa", area_id=area.id)
    lights.add(
        "light.sofa",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    lights.add("light.plug", ON_OFF, state="on")
    entry = await setup_bridge(
        hass, ["light.sofa", "light.plug"], adaptive_brightness=ab(enabled=False)
    )
    entry.area_id = area.id  # convenience for the tests
    return entry


async def _open(hass: HomeAssistant, entry, step: str, sub: str | None = None):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "adaptive_brightness"}
    )
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


def _ab(entry) -> dict:
    """Adaptive Brightness configuration, with each light's settings."""
    return brightness_config(entry.options)


async def test_overview(hass: HomeAssistant, entry) -> None:
    result = await _open(hass, entry, "ab_overview")
    placeholders = result["description_placeholders"]
    assert placeholders["status"] == "disabled"
    assert placeholders["compatible"] == "1"  # the on/off plug is not compatible
    assert "no brightness control" in placeholders["lights"]
    assert "/api/adaptive_homekit/curve?token=" in placeholders["chart"]
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU


async def test_global_profile_saved_live(hass: HomeAssistant, entry) -> None:
    accessory = entry.runtime_data.accessories["light.sofa"]
    result = await _open(hass, entry, "ab_global")
    data = {
        "enabled": True,
        "on_turn_on": True,
        "continuous": False,
        "min_brightness": 5,
        "max_brightness": 90,
        "transition": 120,
        "turn_on_transition": 1,
        "interval": 60,
        "threshold": 3,
        "max_step": 10,
        "suspend_minutes": 60,
        "resume_on_turn_on": False,
        "automations": "ignore",
    }
    bad = await hass.config_entries.options.async_configure(
        result["flow_id"], {**data, "min_brightness": 95}
    )
    assert bad["errors"] == {"base": "invalid_range"}
    result = await hass.config_entries.options.async_configure(bad["flow_id"], data)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    cfg = _ab(entry)
    assert cfg["enabled"] is True
    assert cfg["global"]["continuous"] is False and cfg["global"]["interval"] == 60
    assert cfg["global"]["curve"]  # the curve is kept
    assert entry.runtime_data.accessories["light.sofa"] is accessory  # no restart
    assert entry.runtime_data.brightness_enabled


async def test_global_curve_preview_save_reset(hass: HomeAssistant, entry) -> None:
    result = await _open(hass, entry, "ab_curve")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"points": "25:00 10"}
    )
    assert result["errors"] == {"points": "invalid_curve"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"points": "06:00 20\n12:00 100\n21:00 15", "preview": True}
    )
    assert result["type"] is FlowResultType.FORM  # preview: not saved
    chart = result["description_placeholders"]["chart"]
    points = parse_qs(urlparse(chart[len("![curve](") : -1]).query)["points"][0]
    assert unquote(points) == "06:00 20;12:00 100;21:00 15"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"points": "06:00 20\n12:00 100\n21:00 15"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert _ab(entry)["global"]["curve"] == [["06:00", 20], ["12:00", 100], ["21:00", 15]]

    result = await _open(hass, entry, "ab_curve")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"points": "", "reset": True}
    )
    assert "curve" not in _ab(entry)["global"]  # back to the default curve


async def test_room_profile_and_inheritance(hass: HomeAssistant, entry) -> None:
    result = await _open(hass, entry, "ab_rooms")
    assert "Living room" in result["description_placeholders"]["rooms"]
    assert "Sofa" in result["description_placeholders"]["rooms"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"room": entry.area_id}
    )
    assert result["step_id"] == "ab_room"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": "inherit",
            "on_turn_on": "off",
            "continuous": "inherit",
            "min_brightness": 25,
            "custom_curve": True,
            "points": "00:00 40",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    room = _ab(entry)["rooms"][entry.area_id]
    assert room == {"on_turn_on": False, "min_brightness": 25, "curve": [["00:00", 40]]}
    status = entry.runtime_data.accessories["light.sofa"].brightness.status()
    assert status["level"] == "room" and status["target"] == 40

    result = await _open(hass, entry, "ab_rooms")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"room": entry.area_id}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": "inherit",
            "on_turn_on": "inherit",
            "continuous": "inherit",
            "custom_curve": False,
            "reset": True,
        },
    )
    assert entry.area_id not in _ab(entry)["rooms"]  # inheritance restored


async def test_individual_light_settings(hass: HomeAssistant, entry) -> None:
    other = ar.async_get(hass).async_create("Bedroom")
    result = await _open(hass, entry, "ab_lights")
    assert "profile: **Global**" in result["description_placeholders"]["lights"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"light": "light.sofa"}
    )
    assert result["step_id"] == "ab_light"
    assert result["description_placeholders"]["level"] == "Global"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "area_id": other.id,
            "factor": 0.5,
            "enabled": "inherit",
            "on_turn_on": "inherit",
            "continuous": "off",
            "max_brightness": 30,
            "custom_curve": False,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    light = _ab(entry)["lights"]["light.sofa"]
    assert light == {"area_id": other.id, "factor": 0.5, "continuous": False, "max_brightness": 30}
    bridge = entry.runtime_data
    assert bridge.light_area("light.sofa") == (other.id, "manual")
    status = bridge.accessories["light.sofa"].brightness.status()
    assert status["level"] == "light"
    assert status["target"] == 25  # test curve: 50 % at 20:00, × 0.5

    result = await _open(hass, entry, "ab_lights")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"light": "light.sofa"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "factor": 1,
            "enabled": "inherit",
            "on_turn_on": "inherit",
            "continuous": "inherit",
            "custom_curve": False,
            "reset": True,
        },
    )
    assert "light.sofa" not in _ab(entry)["lights"]
    assert bridge.light_area("light.sofa") == (entry.area_id, "entity")


async def test_curve_view(hass: HomeAssistant, entry, hass_client_no_auth) -> None:
    client = await hass_client_no_auth()
    token = entry.runtime_data.qr_token
    resp = await client.get(f"/api/{DOMAIN}/curve?token=bad&points=00:00%2050")
    assert resp.status == 403
    resp = await client.get(f"/api/{DOMAIN}/curve?token={token}&points=99:00%2050")
    assert resp.status == 400
    resp = await client.get(
        f"/api/{DOMAIN}/curve?token={token}&points=06:00%2020;12:00%20100&now=720&min=10&max=90"
    )
    assert resp.status == 200
    body = await resp.text()
    assert body.startswith("<svg") and "12:00 — 100%" in body and "#ff9800" in body


async def test_entities(hass: HomeAssistant, entry) -> None:
    switch = "switch.test_bridge_adaptive_brightness"
    assert hass.states.get(switch).state == "off"
    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(switch).state == "on"
    assert _ab(entry)["enabled"] is True
    sensor = hass.states.get(entity_id_of(hass, entry, "sensor", "brightness_light_sofa"))
    assert sensor.state == "50"  # default test curve at 20:00
    assert sensor.attributes["level"] == "global"
    assert sensor.attributes["area_id"] == entry.area_id
    assert (
        hass.states.get(entity_id_of(hass, entry, "sensor", "brightness_light_plug")).state
        == "unavailable"
    )
    controlled = hass.states.get("sensor.test_bridge_adaptive_brightness_active_lights")
    assert controlled.state == "1" and controlled.attributes["compatible"] == 1


async def test_levels_and_lists_in_french(hass: HomeAssistant, entry) -> None:
    """Global / Pièce / Individuel shown in the language of Home Assistant."""
    hass.config.language = "fr"
    config = brightness_config(entry.options)
    config["rooms"] = {entry.area_id: {"min_brightness": 25, "curve": [["00:00", 40]]}}
    hass.config_entries.async_update_entry(
        entry, options=with_brightness_config(entry.options, config)
    )
    await hass.async_block_till_done()
    result = await _open(hass, entry, "ab_lights")
    lights = result["description_placeholders"]["lights"]
    assert "profil : **Pièce**" in lights and "pièce : Living room" in lights
    result = await _open(hass, entry, "ab_rooms")
    rooms = result["description_placeholders"]["rooms"]
    assert "profil : **Pièce**" in rooms and "bornes 25–100 %" in rooms
    assert "![day](" in rooms  # the room profile over today is shown in the list
    config = {**config, "lights": {"light.sofa": {"factor": 0.7}}}  # new options, not in place
    hass.config_entries.async_update_entry(
        entry, options=with_brightness_config(entry.options, config)
    )
    await hass.async_block_till_done()
    result = await _open(hass, entry, "ab_overview")
    assert "profil : **Individuel**" in result["description_placeholders"]["lights"]


async def test_room_suggestion_is_only_a_hint(hass: HomeAssistant, entry) -> None:
    bedroom = ar.async_get(hass).async_create("Chambre parentale")
    result = await _open(hass, entry, "ab_rooms")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"room": bedroom.id}
    )
    assert "**5 %**" in result["description_placeholders"]["suggestion"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": "inherit",
            "on_turn_on": "inherit",
            "continuous": "inherit",
            "custom_curve": False,
        },
    )
    assert bedroom.id not in _ab(entry)["rooms"]  # nothing applied automatically


async def test_global_change_from_ui_keeps_customisations(hass: HomeAssistant, entry) -> None:
    config = brightness_config(entry.options)
    config["rooms"] = {entry.area_id: {"curve": [["00:00", 40]], "min_brightness": 25}}
    config["lights"] = {"light.sofa": {"factor": 0.5, "transition": 10}}
    hass.config_entries.async_update_entry(
        entry, options=with_brightness_config(entry.options, config)
    )
    await hass.async_block_till_done()
    result = await _open(hass, entry, "ab_global")
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "enabled": True,
            "on_turn_on": True,
            "continuous": True,
            "min_brightness": 1,
            "max_brightness": 60,
            "transition": 600,
            "turn_on_transition": 2,
            "interval": 120,
            "threshold": 2,
            "max_step": 10,
            "suspend_minutes": 30,
            "resume_on_turn_on": True,
            "automations": "suspend",
        },
    )
    result = await _open(hass, entry, "ab_curve")
    await hass.config_entries.options.async_configure(result["flow_id"], {"points": "00:00 90"})
    await hass.async_block_till_done()
    cfg = _ab(entry)
    assert cfg["rooms"][entry.area_id] == {"curve": [["00:00", 40]], "min_brightness": 25}
    assert cfg["lights"]["light.sofa"] == {"factor": 0.5, "transition": 10}
    status = entry.runtime_data.accessories["light.sofa"].brightness.status()
    assert status["transition"] == 10  # individual value kept
    assert status["max_brightness"] == 60  # new global value inherited
    assert status["target"] == 25  # room curve 40 % × 0.5 = 20 → room minimum 25 %
    assert status["sources"]["curve"] == "room"
