"""Suggested functions: name > form (model library) > room, never applied alone."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, entity_registry as er
import pytest

from custom_components.adaptive_homekit.function_hints import suggest_function

from .common import HUE_WHITE_AMBIANCE, FakeLights, setup_bridge
from .test_adaptive_brightness import ab


@pytest.mark.parametrize(
    ("name", "kind", "room", "function", "clue"),
    [
        # A real installation (names as given by the user, forms from the library).
        ("Plafonnier", "pendant", "Salon", "main", "name"),
        ("Plafonnier entrée", None, "Entrée", "main", "name"),  # ceiling light before entrance
        ("Lampe", "lamp", "Salon", "ambient", "name"),
        ("Hue_aura", "lamp", "Salon", "ambient", "name"),
        ("Lit", "strip", "Chambre", "decorative", "kind"),
        ("Néon", "strip", "Chambre", "decorative", "name"),
        ("Smart LED Bulb", "bulb", "Cuisine", "main", "room"),
        # Other wordings
        ("Lampe de lecture", None, None, "reading", "name"),
        ("Spots plan de travail", "bulb", "Cuisine", "functional", "name"),
        ("Desk lamp", None, None, "work", "name"),
        ("Hallway", None, None, "circulation", "name"),
        ("Main bedroom lamp", None, None, "ambient", "name"),  # "main" alone is not a clue
    ],
)
def test_suggestions(name, kind, room, function, clue) -> None:
    hint = suggest_function(name, kind, room)
    assert hint is not None and (hint.function, hint.clue) == (function, clue)


def test_no_clue_no_suggestion() -> None:
    assert suggest_function("Smart LED Bulb", "bulb", "Chambre") is None
    assert suggest_function("Network light", None, None) is None  # "work" is a whole word only


async def test_suggestions_are_only_applied_when_accepted(hass: HomeAssistant) -> None:
    lights = FakeLights(hass)
    lights.register()
    kitchen = ar.async_get(hass).async_create("Cuisine")
    registry = er.async_get(hass)
    for object_id, name in (("plafonnier", "Plafonnier"), ("neon", "Néon"), ("desk", "Bureau")):
        registry.async_get_or_create("light", "test", object_id, suggested_object_id=object_id)
        lights.add(f"light.{object_id}", {**HUE_WHITE_AMBIANCE, "friendly_name": name}, state="on")
    registry.async_update_entity("light.plafonnier", area_id=kitchen.id)
    config = ab(lights={"light.desk": {"function": "reading"}})  # chosen by the user
    entry = await setup_bridge(
        hass, ["light.plafonnier", "light.neon", "light.desk"], adaptive_brightness=config
    )

    async def open_lights():
        result = await hass.config_entries.options.async_init(entry.entry_id)
        for step in ("adaptive_brightness", "ab_lights"):
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {"next_step_id": step}
            )
        return result

    result = await open_lights()
    text = result["description_placeholders"]["lights"]
    assert "Plafonnier" in text and "**Principal" not in text  # suggested, not applied
    assert entry.options["lights"]["light.desk"]["function"] == "reading"
    assert "light.plafonnier" not in entry.options["lights"]
    options = [
        o["value"] for o in result["data_schema"].schema["accept_suggestions"].config["options"]
    ]
    assert options == ["light.plafonnier", "light.neon"]  # never the light already set

    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["errors"] == {"base": "choose_light"}  # nothing chosen, nothing applied

    result = await open_lights()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"accept_suggestions": ["light.plafonnier"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["lights"]["light.plafonnier"]["function"] == "main"
    assert "light.neon" not in entry.options["lights"]  # not accepted: untouched
    assert entry.options["lights"]["light.desk"]["function"] == "reading"
