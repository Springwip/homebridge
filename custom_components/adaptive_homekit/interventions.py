# SPDX-License-Identifier: GPL-3.0-or-later
"""Our commands and manual changes, shared by both engines.

Every command the bridge sends to a light goes through its accessory, which
records it in the light's :class:`CommandTracker`. Every change of the light is
then classified here, in one place:

* **ours** — our ``Context``, or a reported value our command can produce
  (target, intermediate values during a transition, device rounding);
* **manual**, with its source — Apple Home / Siri / HomeKit scenes, a Home
  Assistant user, an automation / script / scene, or outside Home Assistant
  (manufacturer app, physical remote, wall dimmer).

The engines only react to the result: Adaptive Lighting turns itself off after
a manual *colour* change (like a native HomeKit bulb), Adaptive Brightness
suspends itself after a manual *brightness* change.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import time
from typing import Any, Final

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_MODE,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ColorMode,
)
from homeassistant.const import STATE_ON
from homeassistant.core import Context, State
from homeassistant.util.color import color_temperature_kelvin_to_mired

from .capabilities import COLOR_MODES_WITH_HS, LightCapabilities
from .const import (
    HUE_TOLERANCE,
    KELVIN_TOLERANCE_RATIO,
    MIRED_TOLERANCE,
    OWN_COMMAND_GRACE_SECONDS,
    SATURATION_TOLERANCE,
)

KIND_COLOUR: Final = "colour"
KIND_BRIGHTNESS: Final = "brightness"

SOURCE_HOMEKIT: Final = "homekit"
SOURCE_USER: Final = "home_assistant_user"
SOURCE_AUTOMATION: Final = "home_assistant_automation"
SOURCE_EXTERNAL: Final = "external"
SOURCE_SERVICE: Final = "service"  # this integration's suspend service

# A reported brightness within this many % of what we asked for is ours.
BRIGHTNESS_TOLERANCE: Final = 3
# Extra time after a brightness transition during which late reports are ours.
TRANSITION_GRACE_SECONDS: Final = 15.0

COLOR_SERVICE_KEYS: Final = frozenset(
    {
        "color_temp",
        "color_temp_kelvin",
        "kelvin",
        "hs_color",
        "rgb_color",
        "rgbw_color",
        "rgbww_color",
        "xy_color",
        "color_name",
        "white",
        "effect",
        "profile",
    }
)
BRIGHTNESS_SERVICE_KEYS: Final = frozenset(
    {"brightness", "brightness_pct", "brightness_step", "brightness_step_pct", "profile"}
)


def hue_distance(first: float, second: float) -> float:
    """Distance between two hues (degrees, wrapping at 360)."""
    diff = abs(first - second) % 360
    return min(diff, 360 - diff)


def state_brightness_pct(state: State | None) -> int | None:
    """Brightness of a state in percent (None when off / unknown)."""
    if state is None or state.state != STATE_ON:
        return None
    value = state.attributes.get(ATTR_BRIGHTNESS)
    if value is None:
        return None
    return max(1, round(value / 255 * 100))


@dataclass(slots=True, frozen=True)
class ManualChange:
    """A change the user (or something else than the bridge) made."""

    kind: str  # KIND_COLOUR / KIND_BRIGHTNESS
    source: str
    reason: str


@dataclass(slots=True)
class ColourCommand:
    """A colour (temperature) command we sent."""

    kelvin: int | None
    hs: tuple[float, float] | None
    sent_at: float  # monotonic
    duration: float = 0.0  # transition length (seconds)


@dataclass(slots=True)
class BrightnessCommand:
    """A brightness command we sent (start and end of its transition)."""

    start_pct: int
    target_pct: int
    sent_at: float  # monotonic
    duration: float

    def remaining(self, now: float | None = None) -> float:
        """Seconds left in the transition."""
        now = time.monotonic() if now is None else now
        return max(0.0, self.sent_at + self.duration - now)

    def in_transition(self, now: float | None = None) -> bool:
        """The light is (probably) still fading to the target."""
        return self.duration > 0 and self.remaining(now) > 0

    def matches(self, pct: int, now: float | None = None) -> bool:
        """``pct`` is a value this command can produce (incl. intermediate)."""
        now = time.monotonic() if now is None else now
        if abs(pct - self.target_pct) <= BRIGHTNESS_TOLERANCE:
            return True
        if now > self.sent_at + self.duration + TRANSITION_GRACE_SECONDS:
            return False
        low, high = sorted((self.start_pct, self.target_pct))
        return low - BRIGHTNESS_TOLERANCE <= pct <= high + BRIGHTNESS_TOLERANCE


class CommandTracker:
    """What the bridge asked one light to do, to recognise its own updates."""

    def __init__(self, is_own_context: Callable[[Context | None], bool]) -> None:
        self._is_own_context = is_own_context  # contexts of the bridge's commands
        self.colour: ColourCommand | None = None
        self.brightness: BrightnessCommand | None = None
        # Automation contexts whose brightness is accepted (setting "keep control").
        self._accepted: deque[str] = deque(maxlen=32)

    # ------------------------------------------------------------- record

    def record_colour(
        self, kelvin: int | None, hs: tuple[float, float] | None, duration: float = 0.0
    ) -> ColourCommand:
        """A colour command is being sent."""
        self.colour = ColourCommand(kelvin, hs, time.monotonic(), duration)
        return self.colour

    def record_brightness(self, start_pct: int | None, target_pct: int, duration: float) -> None:
        """A brightness command is being sent."""
        self.brightness = BrightnessCommand(
            start_pct if start_pct is not None else target_pct,
            target_pct,
            time.monotonic(),
            duration,
        )

    def accept_context(self, context: Context) -> None:
        """Changes made with this context are not manual (automation, kept control)."""
        self._accepted.append(context.id)

    # -------------------------------------------------------------- query

    @property
    def brightness_target(self) -> int | None:
        """Brightness we are fading to, while a transition runs."""
        command = self.brightness
        return command.target_pct if command is not None and command.in_transition() else None

    def brightness_remaining(self) -> float:
        """Seconds left in our brightness transition."""
        return self.brightness.remaining() if self.brightness is not None else 0.0

    def colour_adjusting(self) -> bool:
        """Our last colour command is still in its transition."""
        command = self.colour
        return command is not None and time.monotonic() - command.sent_at < command.duration

    def same_colour(self, kelvin: int | None, hs: tuple[float, float] | None) -> bool:
        """This colour is the one we sent last."""
        return self.colour is not None and (self.colour.kelvin, self.colour.hs) == (kelvin, hs)

    def own_brightness(self, state: State) -> bool:
        """The brightness reported in ``state`` comes from our commands."""
        context = state.context
        if self._is_own_context(context) or (context is not None and context.id in self._accepted):
            return True
        pct = state_brightness_pct(state)
        return pct is not None and self.brightness is not None and self.brightness.matches(pct)

    def own_colour(self, state: State) -> bool:
        """The colour reported in ``state`` is the one we asked for (with tolerances)."""
        if self._is_own_context(state.context):
            return True
        expected = self.colour
        if expected is None:
            return False
        attrs = state.attributes
        if expected.kelvin is not None and (kelvin := attrs.get(ATTR_COLOR_TEMP_KELVIN)):
            if abs(kelvin - expected.kelvin) <= max(KELVIN_TOLERANCE_RATIO * expected.kelvin, 30):
                return True
            mired_delta = abs(
                color_temperature_kelvin_to_mired(kelvin)
                - color_temperature_kelvin_to_mired(expected.kelvin)
            )
            if mired_delta <= MIRED_TOLERANCE:
                return True
        if expected.hs is not None and (hs := attrs.get(ATTR_HS_COLOR)):
            if (
                hue_distance(hs[0], expected.hs[0]) <= HUE_TOLERANCE
                and abs(hs[1] - expected.hs[1]) <= SATURATION_TOLERANCE
            ):
                return True
        return False

    def colour_settling(self) -> bool:
        """Late or intermediate colour reports of our last command are expected."""
        expected = self.colour
        return expected is not None and (
            time.monotonic() - expected.sent_at < OWN_COMMAND_GRACE_SECONDS + expected.duration
        )


# --------------------------------------------------------- classification


def from_homekit(colour_written: bool, brightness_written: bool) -> list[ManualChange]:
    """Characteristics written in Apple Home, by Siri or by a HomeKit scene."""
    changes = []
    if colour_written:
        changes.append(ManualChange(KIND_COLOUR, SOURCE_HOMEKIT, "colour changed in HomeKit"))
    if brightness_written:
        changes.append(
            ManualChange(KIND_BRIGHTNESS, SOURCE_HOMEKIT, "brightness changed in HomeKit")
        )
    return changes


def from_service_call(
    service_data: Mapping[str, Any],
    context: Context,
    tracker: CommandTracker,
    keep_control_for_automations: bool,
) -> list[ManualChange]:
    """``light.turn_on`` / ``toggle`` not sent by the bridge.

    UI, automations, scripts, scenes and voice assistants all go through it. A
    colour always counts as manual (Adaptive Lighting ends, as on a native
    bulb). A brightness counts as manual when a user sent it; from an
    automation it does unless the user chose to keep control.
    """
    changes = []
    if COLOR_SERVICE_KEYS.intersection(service_data):
        changes.append(ManualChange(KIND_COLOUR, SOURCE_USER, "colour changed from Home Assistant"))
    if BRIGHTNESS_SERVICE_KEYS.intersection(service_data):
        if context.user_id is not None:
            changes.append(
                ManualChange(KIND_BRIGHTNESS, SOURCE_USER, "brightness changed from Home Assistant")
            )
        elif keep_control_for_automations:
            tracker.accept_context(context)  # its state change is not manual either
        else:
            changes.append(
                ManualChange(KIND_BRIGHTNESS, SOURCE_AUTOMATION, "brightness set by an automation")
            )
    return changes


def external_colour_change(
    old: State, new: State, caps: LightCapabilities, tracker: CommandTracker
) -> ManualChange | None:
    """Colour changed outside HomeKit and Home Assistant services.

    Changes made through Home Assistant services are caught earlier and more
    precisely by :func:`from_service_call`; this is the fallback for the
    manufacturer app or a physical remote, as reported by the light's
    integration.
    """
    old_attrs, new_attrs = old.attributes, new.attributes
    old_mode, new_mode = old_attrs.get(ATTR_COLOR_MODE), new_attrs.get(ATTR_COLOR_MODE)
    if caps.supports_color_temp:
        if new_mode in COLOR_MODES_WITH_HS and old_mode == ColorMode.COLOR_TEMP:
            if tracker.own_colour(new):
                return None
            return ManualChange(KIND_COLOUR, SOURCE_EXTERNAL, "colour selected outside HomeKit")
        if new_mode != ColorMode.COLOR_TEMP:
            return None
        if old_attrs.get(ATTR_COLOR_TEMP_KELVIN) == new_attrs.get(ATTR_COLOR_TEMP_KELVIN):
            return None
    else:  # emulated colour temperature
        if new_mode == ColorMode.COLOR_TEMP and old_mode != ColorMode.COLOR_TEMP:
            if tracker.own_colour(new):
                return None
            return ManualChange(KIND_COLOUR, SOURCE_EXTERNAL, "white mode selected outside HomeKit")
        if old_attrs.get(ATTR_HS_COLOR) == new_attrs.get(ATTR_HS_COLOR):
            return None
    if tracker.own_colour(new) or tracker.colour_settling():
        return None  # ours, or intermediate values during our transition
    return ManualChange(KIND_COLOUR, SOURCE_EXTERNAL, "colour changed outside HomeKit")


def external_brightness_change(
    old: State, new: State, tracker: CommandTracker
) -> ManualChange | None:
    """Brightness changed while the light stayed on, and not by us."""
    old_pct, new_pct = state_brightness_pct(old), state_brightness_pct(new)
    if new_pct is None or old_pct == new_pct or tracker.own_brightness(new):
        return None
    return ManualChange(
        KIND_BRIGHTNESS, SOURCE_EXTERNAL, "brightness changed outside Home Assistant"
    )
