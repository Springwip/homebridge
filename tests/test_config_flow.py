"""Config flow, options flow, entities, services and diagnostics."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.adaptive_homekit.const import (
    CONF_BRIDGE_ENABLED,
    CONF_ENTITIES,
    CONF_LIGHT_SETTINGS,
    DOMAIN,
)
from custom_components.adaptive_homekit.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.adaptive_homekit.helpers import native_homekit_conflicts

from .common import (
    GOVEE_RGB,
    HUE_COLOR,
    HUE_WHITE_AMBIANCE,
    FakeLights,
    enable_adaptive_lighting,
    entity_id_of,
    setup_bridge,
)


async def test_user_flow(hass: HomeAssistant) -> None:
    FakeLights(hass).add("light.bed", HUE_WHITE_AMBIANCE)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"bridge_name": "Lights", "port": 21090}
    )
    assert result["step_id"] == "entities"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"entities": []})
    assert result["errors"] == {"entities": "no_entities"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"entities": ["light.bed"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"bridge_name": "Lights", "port": 21090}
    assert result["options"][CONF_ENTITIES] == ["light.bed"]
    assert result["options"][CONF_BRIDGE_ENABLED] is True
    await hass.async_block_till_done()


async def test_user_flow_port_in_use(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, data={"bridge_name": "x", "port": 21080}).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    # the suggested port skips ports used by other bridges
    schema = result["data_schema"].schema
    port_default = next(k for k in schema if k == "port").default()
    assert port_default == 21081
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"bridge_name": "Lights", "port": 21080}
    )
    assert result["errors"] == {"port": "port_in_use"}
    with patch(
        "custom_components.adaptive_homekit.config_flow._port_available", return_value=False
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"bridge_name": "Lights", "port": 30000}
        )
    assert result["errors"] == {"port": "port_in_use"}


async def test_options_flow(hass: HomeAssistant) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    lights.add("light.strip", GOVEE_RGB)
    lights.add("light.color", HUE_COLOR)
    entry = await setup_bridge(hass, ["light.bed", "light.strip"])

    # overview
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "overview"}
    )
    lights_md = result["description_placeholders"]["lights"]
    assert "Adaptive Lighting ✅" in lights_md
    assert "enable emulation" in lights_md
    assert result["description_placeholders"]["status"] == "running"
    assert result["description_placeholders"]["paired"] == "no"

    # entities
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "entities"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"entities": ["light.bed", "light.strip", "light.color"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert "light.color" in entry.runtime_data.accessories  # reloaded

    # per light settings: enable emulation on the RGB strip
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "light"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"light": "light.strip"}
    )
    assert result["step_id"] == "light_settings"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "adaptive_lighting": True,
            "emulate_color_temp": True,
            "min_kelvin": 5000,
            "max_kelvin": 3000,
        },
    )
    assert result["errors"] == {"base": "invalid_kelvin_range"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "adaptive_lighting": True,
            "emulate_color_temp": True,
            "min_kelvin": 2700,
            "temperature_offset": 5,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_LIGHT_SETTINGS]["light.strip"]["emulate_color_temp"] is True
    strip = entry.runtime_data.accessories["light.strip"]
    assert strip.adaptive is not None and strip.caps.min_kelvin == 2700
    assert strip.adaptive.temperature_adjustment == 5

    # bridge settings: disable the bridge
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "bridge_enabled": False,
            "transition": 2,
            "min_mired_delta": 3,
            "detect_external_changes": False,
            "advertise_ip": " 192.168.1.10 ",
        },
    )
    await hass.async_block_till_done()
    assert entry.options["advertise_ip"] == "192.168.1.10"
    assert not entry.runtime_data.running
    assert hass.states.get("sensor.test_bridge_status").state == "disabled"


async def test_switch_toggles_bridge(hass: HomeAssistant) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    assert hass.states.get("sensor.test_bridge_status").state == "waiting_for_pairing"
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": "switch.test_bridge_homekit_bridge"}, blocking=True
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_BRIDGE_ENABLED] is False
    assert hass.states.get("switch.test_bridge_homekit_bridge").state == "off"
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": "switch.test_bridge_homekit_bridge"}, blocking=True
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.running


async def test_services_and_diagnostics(hass: HomeAssistant) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add(
        "light.bed",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=100,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.bed"])
    acc = entry.runtime_data.accessories["light.bed"]
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()

    diag = await async_get_config_entry_diagnostics(hass, entry)
    light = diag["bridge"]["accessories"]["light.bed"]
    assert light["adaptive_lighting_active"] is True
    assert light["transition"]["points"] > 2
    assert entry.runtime_data.pincode not in str(diag)

    attrs = hass.states.get(
        entity_id_of(hass, entry, "binary_sensor", "adaptive_light_bed")
    ).attributes
    assert attrs["compatibility"] == "native"
    assert attrs["target_kelvin"] > 2000
    assert attrs["schedule_end"] > attrs["schedule_start"]
    assert (
        hass.states.get("binary_sensor.test_bridge_paired_with_apple_home").attributes["setup_code"]
        == entry.runtime_data.pincode
    )

    await hass.services.async_call(
        DOMAIN, "disable_adaptive_lighting", {"entity_id": "light.bed"}, blocking=True
    )
    assert not acc.adaptive_active

    old_pin = entry.runtime_data.pincode
    with patch("pyhap.accessory_driver.AccessoryDriver.load"):
        await hass.services.async_call(
            DOMAIN, "reset_pairing", {"entry_id": entry.entry_id}, blocking=True
        )
        await hass.async_block_till_done()
    assert entry.runtime_data.running
    assert entry.runtime_data.pincode != old_pin


async def test_pairing_notification(hass: HomeAssistant) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    notifications = hass.data["persistent_notification"]
    key = f"{DOMAIN}_{entry.entry_id}_pairing"
    assert key in notifications
    assert entry.runtime_data.pincode in notifications[key]["message"]

    bridge = entry.runtime_data
    bridge.driver.state.paired_clients = {"x": b"y"}  # simulate a pairing
    bridge.async_pairing_changed()
    await hass.async_block_till_done()
    assert key not in notifications
    assert hass.states.get("binary_sensor.test_bridge_paired_with_apple_home").state == "on"


async def test_pairing_qr_view(hass: HomeAssistant, hass_client_no_auth) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    client = await hass_client_no_auth()
    bridge = entry.runtime_data
    resp = await client.get(f"/api/{DOMAIN}/pairingqr?{entry.entry_id}-wrong")
    assert resp.status == 403
    resp = await client.get(f"/api/{DOMAIN}/pairingqr?{entry.entry_id}-{bridge.qr_token}")
    assert resp.status in (200, 404)  # 404 only when PyQRCode is not installed
    if resp.status == 200:
        assert b"<svg" in await resp.read()


async def test_native_homekit_conflicts(hass: HomeAssistant) -> None:
    MockConfigEntry(
        domain="homekit",
        title="HASS Bridge",
        options={"filter": {"include_domains": ["light"], "exclude_entities": ["light.ok"]}},
    ).add_to_hass(hass)
    MockConfigEntry(
        domain="homekit",
        title="Accessory",
        options={"filter": {"include_entities": ["light.tv"]}},
    ).add_to_hass(hass)
    conflicts = native_homekit_conflicts(hass, ["light.bed", "light.ok", "light.tv"])
    assert conflicts == {"light.bed": "HASS Bridge", "light.tv": "Accessory"}


async def test_remove_entry_cleans_storage(hass: HomeAssistant) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add("light.bed", HUE_WHITE_AMBIANCE)
    entry = await setup_bridge(hass, ["light.bed"])
    with patch("custom_components.adaptive_homekit.storage.Store.async_remove") as remove:
        assert await hass.config_entries.async_remove(entry.entry_id)
    remove.assert_called_once()
