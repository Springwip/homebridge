"""Adaptive Brightness inside Home Assistant (both modes, manual changes, rooms)."""

from __future__ import annotations

from datetime import datetime, timedelta
import itertools
from zoneinfo import ZoneInfo

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.adaptive_homekit.brightness_profiles import default_config
from custom_components.adaptive_homekit.const import DOMAIN

from .al_payloads import HOUR, Entry
from .common import (
    DIMMER,
    HUE_WHITE_AMBIANCE,
    ON_OFF,
    FakeLights,
    enable_adaptive_lighting,
    hap_write,
    setup_bridge,
)

PARIS = ZoneInfo("Europe/Paris")
# Gentle evening curve: 18:00 → 70 %, 22:00 → 30 %, 06:00 → 10 %
EVENING = [["06:00", 10], ["18:00", 70], ["22:00", 30]]


def ab(enabled: bool = True, rooms=None, lights=None, **global_settings) -> dict:
    """Adaptive Brightness configuration for tests."""
    cfg = default_config()
    cfg["enabled"] = enabled
    cfg["global"] = {
        "mode": "curve",  # these tests exercise the hourly curve; see test_solar_engine.py
        "curve": EVENING,
        "interval": 60,
        "transition": 30,
        **global_settings,
    }
    cfg["rooms"] = rooms or {}
    cfg["lights"] = lights or {}
    return cfg


@pytest.fixture
async def paris(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> FrozenDateTimeFactory:
    await hass.config.async_set_time_zone("Europe/Paris")
    freezer.move_to(datetime(2026, 11, 30, 18, 0, tzinfo=PARIS))
    return freezer


@pytest.fixture
def lights(hass: HomeAssistant) -> FakeLights:
    fake = FakeLights(hass)
    fake.register()
    return fake


async def advance(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def brightness_calls(lights: FakeLights, entity_id: str) -> list[dict]:
    return [c for c in lights.calls_for(entity_id) if "brightness_pct" in c]


def pct(hass: HomeAssistant, entity_id: str) -> int:
    return round(hass.states.get(entity_id).attributes["brightness"] / 255 * 100)


async def _setup(hass, lights, state="off", brightness=200, config=None, **light_attrs):
    lights.add(
        "light.lamp",
        HUE_WHITE_AMBIANCE,
        state=state,
        brightness=brightness,
        color_mode="color_temp",
        color_temp_kelvin=3000,
        **light_attrs,
    )
    entry = await setup_bridge(hass, ["light.lamp"], adaptive_brightness=config or ab())
    return entry, entry.runtime_data.accessories["light.lamp"]


# ------------------------------------------------------------ turn on mode


async def test_turn_on_from_home_assistant_applies_target(hass, lights, paris) -> None:
    paris.move_to(datetime(2026, 11, 30, 20, 0, tzinfo=PARIS))  # curve: 50 %
    _, acc = await _setup(hass, lights)
    await hass.services.async_call("light", "turn_on", {"entity_id": "light.lamp"}, blocking=True)
    await hass.async_block_till_done()
    call = brightness_calls(lights, "light.lamp")[-1]
    assert call["brightness_pct"] == 50
    assert call["transition"] == 0.5  # quick at turn on
    assert pct(hass, "light.lamp") == 50
    assert not acc.brightness.suspended


async def test_turn_on_from_homekit_single_command(hass, lights, paris) -> None:
    paris.move_to(datetime(2026, 11, 30, 22, 0, tzinfo=PARIS))  # curve: 30 %
    _, acc = await _setup(hass, lights)
    hap_write(acc, {"On": 1})
    await hass.async_block_till_done()
    calls = lights.calls_for("light.lamp")
    assert len(calls) == 1
    assert calls[0]["brightness_pct"] == 30 and calls[0]["service"] == "turn_on"
    assert not acc.brightness.suspended


async def test_turn_on_mode_can_be_disabled(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, config=ab(on_turn_on=False, continuous=False))
    hap_write(acc, {"On": 1})
    await hass.async_block_till_done()
    assert "brightness_pct" not in lights.calls_for("light.lamp")[-1]


async def test_turn_on_only_mode_does_not_adjust_afterwards(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, config=ab(continuous=False))
    hap_write(acc, {"On": 1})
    await hass.async_block_till_done()
    lights.calls.clear()
    for _ in range(120):
        await advance(hass, paris, 60)
    assert brightness_calls(lights, "light.lamp") == []


# ------------------------------------------------------------ continuous


async def test_continuous_adjustment_is_gradual(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=178)  # 70 % at 18:00
    sent = []
    for _ in range(4 * 60):  # 18:00 → 22:00, one evaluation per minute
        await advance(hass, paris, 60)
        sent.extend(c["brightness_pct"] for c in brightness_calls(lights, "light.lamp"))
        lights.calls.clear()
    assert sent, "no adjustment sent"
    assert sent == sorted(sent, reverse=True)  # always going down
    assert sent[-1] == 30
    # threshold 2 %: about 20 commands for 40 %, not one per minute
    assert 10 <= len(sent) <= 25
    assert max(a - b for a, b in itertools.pairwise(sent)) <= 3  # no jumps
    assert not acc.brightness.suspended  # our own changes are never "manual"


async def test_no_transition_light_moves_by_steps(hass, lights, paris) -> None:
    lights.add("light.dim", DIMMER, state="on", brightness=255)
    entry = await setup_bridge(hass, ["light.dim"], adaptive_brightness=ab(max_step=10))
    await advance(hass, paris, 60)
    calls = brightness_calls(lights, "light.dim")
    assert calls[-1]["brightness_pct"] == 90  # 100 → 70 target, capped to 10 % steps
    assert "transition" not in calls[-1]
    assert entry.runtime_data.accessories["light.dim"].brightness is not None


async def test_never_turns_off_and_skips_on_off_lights(hass, lights, paris) -> None:
    lights.add("light.plug", ON_OFF, state="on")
    lights.add(
        "light.lamp",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=100,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    curve = [["00:00", 1]]
    entry = await setup_bridge(
        hass, ["light.plug", "light.lamp"], adaptive_brightness=ab(curve=curve, min_brightness=1)
    )
    for _ in range(5):
        await advance(hass, paris, 60)
    assert entry.runtime_data.accessories["light.plug"].brightness is None
    assert all(c.service == "turn_on" for c in lights.calls)
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 1
    assert hass.states.get("light.lamp").state == "on"


async def test_no_command_loop_when_settled(hass, lights, paris) -> None:
    _, _acc = await _setup(
        hass, lights, state="on", brightness=200, config=ab(curve=[["00:00", 40]])
    )
    await advance(hass, paris, 60)
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 40
    lights.calls.clear()
    for _ in range(60):
        await advance(hass, paris, 60)
    assert lights.calls == []


# ------------------------------------------------------------ manual changes


async def test_homekit_brightness_suspends_then_resumes(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=178)
    hap_write(acc, {"Brightness": 90})
    await hass.async_block_till_done()
    assert acc.brightness.suspended
    assert acc.brightness.suspend_source == "homekit"
    lights.calls.clear()
    for _ in range(119):
        await advance(hass, paris, 60)
    assert brightness_calls(lights, "light.lamp") == []  # does not fight the user
    assert pct(hass, "light.lamp") == 90
    await advance(hass, paris, 120)  # 2 h elapsed
    assert not acc.brightness.suspended
    assert brightness_calls(lights, "light.lamp")  # back under control


async def test_user_change_in_home_assistant_suspends(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=178)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": "light.lamp", "brightness_pct": 80},
        blocking=True,
        context=Context(user_id="abc"),
    )
    await hass.async_block_till_done()
    assert acc.brightness.suspended and acc.brightness.suspend_source == "home_assistant_user"


async def test_automation_brightness_default_suspends(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=178)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": "light.lamp", "brightness": 255},
        blocking=True,
        context=Context(),
    )
    await hass.async_block_till_done()
    assert acc.brightness.suspend_source == "home_assistant_automation"


async def test_automation_brightness_can_be_ignored(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=178, config=ab(automations="ignore"))
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": "light.lamp", "brightness_pct": 100},
        blocking=True,
        context=Context(),
    )
    await hass.async_block_till_done()
    assert not acc.brightness.suspended
    await advance(hass, paris, 60)
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 70


async def test_external_change_suspends_but_own_fade_does_not(hass, lights, paris) -> None:
    _, acc = await _setup(
        hass, lights, state="on", brightness=255, config=ab(curve=[["00:00", 40]], transition=300)
    )
    await advance(hass, paris, 60)
    assert acc.brightness.in_transition()
    # a Zigbee light reports intermediate values while fading 100 → 40 %
    for value in (230, 190, 150, 120):
        lights.report("light.lamp", brightness=value)
        await hass.async_block_till_done()
    assert not acc.brightness.suspended
    await advance(hass, paris, 400)
    lights.report("light.lamp", brightness=102)  # settled at 40 %
    await hass.async_block_till_done()
    assert not acc.brightness.suspended
    lights.report("light.lamp", brightness=255)  # Hue app / wall dimmer
    await hass.async_block_till_done()
    assert acc.brightness.suspended and acc.brightness.suspend_source == "external"


async def test_resume_at_next_turn_on(hass, lights, paris) -> None:
    paris.move_to(datetime(2026, 11, 30, 22, 0, tzinfo=PARIS))
    _, acc = await _setup(hass, lights, state="on", brightness=178)
    hap_write(acc, {"Brightness": 90})
    await hass.async_block_till_done()
    assert acc.brightness.suspended
    hap_write(acc, {"On": 0})
    await hass.async_block_till_done()
    assert acc.brightness.suspended  # still suspended while off...
    await advance(hass, paris, 30)
    lights.calls.clear()
    hap_write(acc, {"On": 1})  # ...and resumed by the next turn on
    await hass.async_block_till_done()
    assert not acc.brightness.suspended
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 30


async def test_resume_on_turn_on_can_be_disabled(hass, lights, paris) -> None:
    _, acc = await _setup(
        hass, lights, state="on", brightness=178, config=ab(resume_on_turn_on=False)
    )
    hap_write(acc, {"Brightness": 90})
    hap_write(acc, {"On": 0})
    await hass.async_block_till_done()
    await advance(hass, paris, 30)
    lights.calls.clear()
    hap_write(acc, {"On": 1})
    await hass.async_block_till_done()
    assert acc.brightness.suspended
    assert "brightness_pct" not in lights.calls_for("light.lamp")[-1]


async def test_turn_on_with_explicit_brightness_is_respected(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights)
    await hass.services.async_call(
        "light",
        "turn_on",
        {"entity_id": "light.lamp", "brightness_pct": 100},
        blocking=True,
        context=Context(user_id="abc"),
    )
    await hass.async_block_till_done()
    assert acc.brightness.suspended
    assert pct(hass, "light.lamp") == 100
    assert len(lights.calls_for("light.lamp")) == 1  # not overridden


async def test_resume_and_suspend_services(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=255)
    await hass.services.async_call(
        DOMAIN,
        "suspend_adaptive_brightness",
        {"entity_id": "light.lamp", "minutes": 30},
        blocking=True,
    )
    assert acc.brightness.suspended
    lights.calls.clear()
    await hass.services.async_call(
        DOMAIN, "resume_adaptive_brightness", {"entity_id": "light.lamp"}, blocking=True
    )
    await hass.async_block_till_done()
    assert not acc.brightness.suspended
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 70


# ------------------------------------------------------------ rooms & profiles


async def test_rooms_from_area_registry_and_manual(hass, lights, paris) -> None:
    areas = ar.async_get(hass)
    bedroom = areas.async_create("Bedroom")
    living = areas.async_create("Living room")
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    config_entry = MockConfigEntry(domain="test")
    config_entry.add_to_hass(hass)
    device = devices.async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("test", "dev")}
    )
    devices.async_update_device(device.id, area_id=living.id)
    entities.async_get_or_create("light", "test", "a", suggested_object_id="bed")
    entities.async_update_entity("light.bed", area_id=bedroom.id)
    entities.async_get_or_create(
        "light", "test", "b", suggested_object_id="sofa", device_id=device.id
    )
    entities.async_get_or_create("light", "test", "c", suggested_object_id="hall")
    entities.async_get_or_create("light", "test", "d", suggested_object_id="moved")
    for entity_id in ("light.bed", "light.sofa", "light.hall", "light.moved"):
        lights.add(
            entity_id,
            HUE_WHITE_AMBIANCE,
            state="on",
            brightness=128,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    config = ab(
        rooms={bedroom.id: {"curve": [["00:00", 5]]}, living.id: {"curve": [["00:00", 25]]}},
        lights={"light.moved": {"area_id": bedroom.id, "factor": 2}},
    )
    entry = await setup_bridge(
        hass, ["light.bed", "light.sofa", "light.hall", "light.moved"], adaptive_brightness=config
    )
    bridge = entry.runtime_data
    assert bridge.light_area("light.bed") == (bedroom.id, "entity")
    assert bridge.light_area("light.sofa") == (living.id, "device")
    assert bridge.light_area("light.hall") == (None, "none")
    assert bridge.light_area("light.moved") == (bedroom.id, "manual")
    status = {e: a.brightness.status() for e, a in bridge.accessories.items()}
    assert (status["light.bed"]["level"], status["light.bed"]["target"]) == ("room", 5)
    assert (status["light.sofa"]["level"], status["light.sofa"]["target"]) == ("room", 25)
    assert status["light.hall"]["level"] == "global"
    assert (status["light.moved"]["level"], status["light.moved"]["target"]) == ("light", 10)


async def test_light_profile_isolation_and_disable(hass, lights, paris) -> None:
    for entity_id in ("light.a", "light.b"):
        lights.add(
            entity_id,
            HUE_WHITE_AMBIANCE,
            state="on",
            brightness=255,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    config = ab(lights={"light.b": {"enabled": False}})
    entry = await setup_bridge(hass, ["light.a", "light.b"], adaptive_brightness=config)
    await advance(hass, paris, 60)
    assert brightness_calls(lights, "light.a")
    assert brightness_calls(lights, "light.b") == []
    assert not entry.runtime_data.accessories["light.b"].brightness.active


async def test_live_config_change_without_restart(hass, lights, paris) -> None:
    entry, acc = await _setup(hass, lights, state="on", brightness=255, config=ab(enabled=False))
    await advance(hass, paris, 120)
    assert brightness_calls(lights, "light.lamp") == []
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "adaptive_brightness": ab(curve=[["00:00", 33]])}
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.accessories["light.lamp"] is acc  # HomeKit not restarted
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 33


# ------------------------------------------------------------ robustness


async def test_restart_keeps_suspension(hass, lights, paris) -> None:
    entry, acc = await _setup(hass, lights, state="on", brightness=178)
    hap_write(acc, {"Brightness": 90})
    await hass.async_block_till_done()
    until = acc.brightness.suspended_until
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    restored = entry.runtime_data.accessories["light.lamp"]
    assert restored is not acc
    assert restored.brightness.suspended and restored.brightness.suspended_until == until
    lights.calls.clear()
    await advance(hass, paris, 60)
    assert brightness_calls(lights, "light.lamp") == []


async def test_unavailable_light_and_reconnection(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=255)
    hass.states.async_set("light.lamp", STATE_UNAVAILABLE, {})
    await hass.async_block_till_done()
    lights.calls.clear()
    for _ in range(10):
        await advance(hass, paris, 60)
    assert lights.calls == []
    lights.add(
        "light.lamp",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=255,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    await hass.async_block_till_done()
    # applied as soon as it is back (18:10 on the curve → 68 %)
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 68
    assert acc.brightness.target_pct() == 68


async def test_dozens_of_lights_are_staggered(hass, lights, paris) -> None:
    ids = [f"light.l{i}" for i in range(40)]
    for entity_id in ids:
        lights.add(
            entity_id,
            HUE_WHITE_AMBIANCE,
            state="on",
            brightness=255,
            color_mode="color_temp",
            color_temp_kelvin=3000,
        )
    await setup_bridge(hass, ids, adaptive_brightness=ab())
    paris.tick(timedelta(seconds=60))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    first_wave = len(lights.calls)
    for _ in range(4 * 15):  # the queue is served slot by slot (0.25 s)
        await advance(hass, paris, 0.25)
    assert first_wave < 40
    assert len({c.data["entity_id"] for c in lights.calls}) == 40


# ------------------------------------------------------- with Adaptive Lighting


async def test_works_together_with_adaptive_lighting(hass, lights, paris) -> None:
    _, acc = await _setup(
        hass, lights, state="on", brightness=255, config=ab(curve=[["00:00", 40]], transition=600)
    )
    now = int(paris().timestamp() * 1000) if callable(paris) else None
    enable_adaptive_lighting(acc, now, [Entry(400, -0.5, 0), Entry(200, -0.5, 2 * HOUR, 0)])
    await hass.async_block_till_done()
    assert acc.adaptive_active
    lights.calls.clear()
    await advance(hass, paris, 60)
    call = brightness_calls(lights, "light.lamp")[-1]
    # one command for both engines: brightness + temperature for that brightness
    assert call["brightness_pct"] == 40 and "color_temp_kelvin" in call
    assert call["transition"] == 600
    # Adaptive Lighting keeps updating the temperature during the fade without
    # breaking it: it sends the same brightness target and the time left.
    lights.calls.clear()
    for _ in range(5):
        await advance(hass, paris, 60)
    for c in lights.calls_for("light.lamp"):
        assert c.get("brightness_pct") == 40
        assert c["transition"] < 600
    assert acc.adaptive_active and not acc.brightness.suspended
    # brightness changes do not disable Adaptive Lighting, colour changes do
    # not suspend Adaptive Brightness
    hap_write(acc, {"ColorTemperature": 300})
    await hass.async_block_till_done()
    assert not acc.adaptive_active and not acc.brightness.suspended


async def test_adaptive_lighting_unchanged_when_brightness_disabled(hass, lights, paris) -> None:
    _, acc = await _setup(hass, lights, state="on", brightness=128, config=ab(enabled=False))
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    call = lights.calls_for("light.lamp")[-1]
    assert "color_temp_kelvin" in call and "brightness_pct" not in call


# ------------------------------------------------------------ migration


async def test_migration_from_previous_version(hass, lights) -> None:
    lights.add("light.lamp", HUE_WHITE_AMBIANCE)
    old_options = {
        "entities": ["light.lamp"],
        "bridge_enabled": True,
        "transition": 1,
        "min_mired_delta": 2,
        "detect_external_changes": True,
        "light_settings": {"light.lamp": {"min_kelvin": 2700}},
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Old",
        version=1,
        minor_version=1,
        data={"bridge_name": "Old", "port": 21098},
        options=old_options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.minor_version == 4
    expected = default_config()
    del expected["lights"]  # per-light settings live in options["lights"] since 1.4
    assert entry.options["adaptive_brightness"] == expected
    assert entry.options["lights"] == {"light.lamp": {"min_kelvin": 2700}}  # moved, not lost
    assert "light_settings" not in entry.options
    for key, value in old_options.items():
        if key != "light_settings":
            assert entry.options[key] == value  # nothing lost
    assert not entry.runtime_data.brightness_enabled  # off until the user enables it


async def test_resume_at_turn_on_when_off_was_not_seen(hass, lights, paris) -> None:
    """Light switched off while Home Assistant was restarting."""
    paris.move_to(datetime(2026, 11, 30, 22, 0, tzinfo=PARIS))
    entry, acc = await _setup(hass, lights, state="on", brightness=178)
    hap_write(acc, {"Brightness": 90})
    await hass.async_block_till_done()
    assert acc.brightness.suspended
    await hass.config_entries.async_unload(entry.entry_id)
    lights.report("light.lamp", state="off")  # not observed by the bridge
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    acc = entry.runtime_data.accessories["light.lamp"]
    assert acc.brightness.suspended  # restored
    lights.calls.clear()
    hap_write(acc, {"On": 1})
    await hass.async_block_till_done()
    assert not acc.brightness.suspended
    assert brightness_calls(lights, "light.lamp")[-1]["brightness_pct"] == 30
