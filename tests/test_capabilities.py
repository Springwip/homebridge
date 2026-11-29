"""Capability detection."""

from homeassistant.core import State

from custom_components.adaptive_homekit.capabilities import (
    AdaptiveLightingSupport,
    LightCapabilities,
    detect_capabilities,
)

from .common import DIMMER, GOVEE_CT, GOVEE_RGB, HUE_COLOR, HUE_WHITE_AMBIANCE, ON_OFF


def caps(attrs, settings=None) -> LightCapabilities:
    return detect_capabilities(State("light.test", "on", attrs), settings)


def test_hue_white_ambiance() -> None:
    cap = caps(HUE_WHITE_AMBIANCE)
    assert cap.adaptive_lighting is AdaptiveLightingSupport.NATIVE
    assert cap.supports_transition and not cap.supports_color
    assert (cap.min_mired, cap.max_mired) == (153, 454)


def test_hue_color() -> None:
    cap = caps(HUE_COLOR)
    assert cap.adaptive_lighting is AdaptiveLightingSupport.NATIVE
    assert cap.supports_color and cap.exposes_color_temp


def test_govee_with_white() -> None:
    cap = caps(GOVEE_CT)
    assert cap.adaptive_lighting is AdaptiveLightingSupport.NATIVE
    assert cap.min_mired == 111  # 9000 K


def test_rgb_only_needs_emulation() -> None:
    cap = caps(GOVEE_RGB)
    assert cap.adaptive_lighting is AdaptiveLightingSupport.UNSUPPORTED
    assert "emulation" in cap.unsupported_reason
    assert not cap.offers_adaptive_lighting
    emulated = caps(GOVEE_RGB, {"emulate_color_temp": True})
    assert emulated.adaptive_lighting is AdaptiveLightingSupport.EMULATED
    assert emulated.offers_adaptive_lighting and emulated.emulated


def test_dimmer_and_onoff_unsupported() -> None:
    assert caps(DIMMER).adaptive_lighting is AdaptiveLightingSupport.UNSUPPORTED
    assert caps(ON_OFF).adaptive_lighting is AdaptiveLightingSupport.UNSUPPORTED
    assert not caps(ON_OFF).supports_brightness
    # emulation cannot help a light without colour
    assert not caps(DIMMER, {"emulate_color_temp": True}).offers_adaptive_lighting


def test_user_limits_and_disable() -> None:
    cap = caps(
        HUE_WHITE_AMBIANCE, {"min_kelvin": 2700, "max_kelvin": 5000, "temperature_offset": 10}
    )
    assert (cap.min_kelvin, cap.max_kelvin) == (2700, 5000)
    assert (cap.min_mired, cap.max_mired) == (200, 370)
    assert cap.temperature_offset == 10
    # overrides cannot widen the device range
    wide = caps(HUE_WHITE_AMBIANCE, {"min_kelvin": 1000, "max_kelvin": 10000})
    assert (wide.min_kelvin, wide.max_kelvin) == (2202, 6535)
    off = caps(HUE_WHITE_AMBIANCE, {"adaptive_lighting": False})
    assert off.adaptive_lighting is AdaptiveLightingSupport.DISABLED
    assert not off.offers_adaptive_lighting


def test_serialization_roundtrip() -> None:
    cap = caps(HUE_COLOR)
    assert LightCapabilities.from_dict(cap.as_dict()) == cap


def test_homekit_safe_name() -> None:
    from custom_components.adaptive_homekit.helpers import homekit_safe_name

    assert homekit_safe_name("Salon – Lampe (Hue) 💡") == "Salon Lampe Hue"
    assert homekit_safe_name("Chambre d'amis") == "Chambre d'amis"
    assert homekit_safe_name("***") == "Light"
    assert len(homekit_safe_name("x" * 100)) == 64
