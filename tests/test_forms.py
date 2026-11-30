"""Every form serialises like the Home Assistant frontend does (probatio)."""

from __future__ import annotations

from typing import Any

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowHandler, FlowResultType
from homeassistant.helpers import (
    area_registry as ar,
    config_validation as cv,
    entity_registry as er,
)
import probatio
import pytest

from custom_components.adaptive_homekit.const import DOMAIN

from .common import HUE_WHITE_AMBIANCE, FakeLights, setup_bridge
from .test_adaptive_brightness import ab

FORMS = {
    "user",
    "entities",
    "overview",
    "light",
    "light_settings",
    "settings",
    "ab_overview",
    "ab_global",
    "ab_curve",
    "ab_rooms",
    "ab_room",
    "ab_functions",
    "ab_function",
    "ab_lights",
    "ab_light",
    "device_list",
    "device",
    "device_settings",
}


@pytest.fixture
def serialized(monkeypatch) -> dict[str, list[Any]]:
    """Serialise each form shown, exactly like the frontend view."""
    seen: dict[str, list[Any]] = {}
    original = FlowHandler.async_show_form

    def show_form(self, **kwargs: Any):
        result = original(self, **kwargs)
        schema = result.get("data_schema")
        fields = (
            probatio.to_field_list(schema, custom_serializer=cv.custom_serializer)
            if schema is not None
            else []
        )
        seen[result["step_id"]] = fields
        return result

    monkeypatch.setattr(FlowHandler, "async_show_form", show_form)
    return seen


async def _menu(hass, flow_id, step):
    return await hass.config_entries.options.async_configure(flow_id, {"next_step_id": step})


async def test_every_form_serialises(hass: HomeAssistant, serialized) -> None:
    lights = FakeLights(hass)
    lights.register()
    er.async_get(hass).async_get_or_create("light", "test", "lamp", suggested_object_id="lamp")
    area = ar.async_get(hass).async_create("Office")
    lights.add(
        "light.lamp",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=128,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.lamp"], adaptive_brightness=ab())

    # Setup flow (a second bridge, first two forms).
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"bridge_name": "Second", "port": 21150}
    )
    assert result["step_id"] == "entities"

    async def options(*steps: str, then: dict[str, Any] | None = None):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        for step in steps:
            result = await _menu(hass, result["flow_id"], step)
        if then is not None:
            result = await hass.config_entries.options.async_configure(result["flow_id"], then)
        assert result["type"] in (FlowResultType.FORM, FlowResultType.MENU)
        return result

    await options("overview")
    await options("entities")
    await options("light", then={"light": "light.lamp"})
    await options("settings")
    for step in ("ab_overview", "ab_global", "ab_curve", "ab_functions", "ab_lights"):
        await options("adaptive_brightness", step)
    await options("adaptive_brightness", "ab_rooms", then={"room": area.id})
    await options("adaptive_brightness", "ab_functions", then={"function_profile": "reading"})
    await options("adaptive_brightness", "ab_lights", then={"light": "light.lamp"})
    await options("devices", "device_list", then={"device": "light.lamp"})
    await options("devices", "device_settings")

    assert set(serialized) >= FORMS, FORMS - set(serialized)
    light_form = {field["name"] for field in serialized["ab_light"]}
    assert {"function", "factor", "mode", "night_behaviour"} <= light_form


async def test_brand_icon_is_served(hass: HomeAssistant, hass_client) -> None:
    """Home Assistant serves the integration's own icon (custom_components/.../brand)."""
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, "brands", {})
    client = await hass_client()
    for image in ("icon.png", "icon@2x.png", "logo.png", "dark_icon.png"):  # logo / dark: fallback
        response = await client.get(f"/api/brands/integration/{DOMAIN}/{image}")
        assert response.status == 200, image
        assert response.headers["Content-Type"] == "image/png"
