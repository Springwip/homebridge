"""Shared command tracking and manual-change classification (both engines)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from homeassistant.core import Context, HomeAssistant, State
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.adaptive_homekit.capabilities import detect_capabilities
from custom_components.adaptive_homekit.interventions import (
    KIND_BRIGHTNESS,
    KIND_COLOUR,
    SOURCE_AUTOMATION,
    SOURCE_EXTERNAL,
    SOURCE_HOMEKIT,
    SOURCE_USER,
    CommandTracker,
    external_brightness_change,
    external_colour_change,
    from_homekit,
    from_service_call,
)

from .common import (
    HUE_WHITE_AMBIANCE,
    FakeLights,
    enable_adaptive_lighting,
    hap_write,
    setup_bridge,
)
from .test_adaptive_brightness import ab

OURS = Context()


def tracker() -> CommandTracker:
    return CommandTracker(lambda context: context is not None and context.id == OURS.id)


def ct(kelvin: int, pct: int = 50, context: Context | None = None) -> State:
    return State(
        "light.x",
        "on",
        {"color_mode": "color_temp", "color_temp_kelvin": kelvin, "brightness": round(pct * 2.55)},
        context=context,
    )


CAPS = detect_capabilities(State("light.x", "on", HUE_WHITE_AMBIANCE))


def test_homekit_sources() -> None:
    changes = from_homekit(True, True)
    assert [(c.kind, c.source) for c in changes] == [
        (KIND_COLOUR, SOURCE_HOMEKIT),
        (KIND_BRIGHTNESS, SOURCE_HOMEKIT),
    ]
    assert from_homekit(False, False) == []


def test_service_calls_user_automation_and_kept_control() -> None:
    commands = tracker()
    user = Context(user_id="abc")
    automation = Context()
    assert [c.source for c in from_service_call({"brightness": 10}, user, commands, False)] == [
        SOURCE_USER
    ]
    assert [
        c.source for c in from_service_call({"brightness": 10}, automation, commands, False)
    ] == [SOURCE_AUTOMATION]
    # "Keep control" for automations: no change, and its state update is not manual either.
    assert from_service_call({"brightness_pct": 10}, automation, commands, True) == []
    assert commands.own_brightness(ct(3000, 10, automation))
    # A colour always ends Adaptive Lighting, whoever sent it.
    colour = from_service_call({"effect": "colorloop"}, automation, commands, True)
    assert [c.kind for c in colour] == [KIND_COLOUR]
    assert from_service_call({"transition": 2}, user, commands, False) == []


def test_own_colour_with_device_rounding_and_late_reports() -> None:
    commands = tracker()
    commands.record_colour(2700, None, duration=5)
    old, new = ct(4000), ct(2712)  # Hue rounds through mireds
    assert external_colour_change(old, new, CAPS, commands) is None
    # A different temperature while our command settles: intermediate value, ignored.
    assert external_colour_change(old, ct(3500), CAPS, commands) is None
    with patch("custom_components.adaptive_homekit.interventions.time.monotonic") as clock:
        clock.return_value = commands.colour.sent_at + 60
        change = external_colour_change(old, ct(3500), CAPS, commands)
    assert change is not None and change.source == SOURCE_EXTERNAL


def test_own_brightness_during_transition_only() -> None:
    commands = tracker()
    commands.record_brightness(20, 80, duration=30)
    assert commands.brightness_target == 80
    assert external_brightness_change(ct(3000, 20), ct(3000, 45), commands) is None  # mid-fade
    with patch("custom_components.adaptive_homekit.interventions.time.monotonic") as clock:
        clock.return_value = commands.brightness.sent_at + 120
        assert commands.brightness_target is None
        change = external_brightness_change(ct(3000, 80), ct(3000, 45), commands)
    assert change is not None and change.kind == KIND_BRIGHTNESS
    assert external_brightness_change(ct(3000, 20), ct(3000, 45, OURS), commands) is None


async def test_homekit_colour_during_brightness_fade(hass: HomeAssistant, freezer) -> None:
    """Both engines active, a fade running, then the user picks a colour in Apple Home."""
    lights = FakeLights(hass)
    lights.register()
    lights.add(
        "light.x",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=50,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.x"], adaptive_brightness=ab(transition=60))
    acc = entry.runtime_data.accessories["light.x"]
    enable_adaptive_lighting(acc)
    await hass.async_block_till_done()
    acc.send_brightness(80, 60, start_pct=20)
    await hass.async_block_till_done()
    assert acc.commands.brightness_target == 80 and acc.adaptive_active
    hap_write(acc, {"ColorTemperature": 400})
    await hass.async_block_till_done()
    assert not acc.adaptive_active  # manual colour: AL off, like a native bulb
    assert not acc.brightness.suspended  # a colour is not a brightness change
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert acc.sync_state() in ("adjusting", "in_sync")


async def test_failing_light_warns_once_then_recovers(hass: HomeAssistant, caplog) -> None:
    lights = FakeLights(hass)
    lights.register()
    lights.add(
        "light.x",
        HUE_WHITE_AMBIANCE,
        state="on",
        brightness=50,
        color_mode="color_temp",
        color_temp_kelvin=3000,
    )
    entry = await setup_bridge(hass, ["light.x"])
    acc = entry.runtime_data.accessories["light.x"]
    lights.fail = True
    for _ in range(5):
        hap_write(acc, {"Brightness": 40})
        await hass.async_block_till_done()
    warnings = [r for r in caplog.records if r.levelname == "WARNING" and "failed" in r.message]
    assert len(warnings) == 1 and acc.sync_state() == "error"
    lights.fail = False
    hap_write(acc, {"Brightness": 60})
    await hass.async_block_till_done()
    assert any("succeed again" in r.message for r in caplog.records)
    assert acc.last_error is None
