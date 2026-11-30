"""Adaptive Brightness: time-of-day brightness for each exposed light.

Two modes, independent from each other and from Adaptive Lighting:

* **Brightness on turn on**: when a light goes from OFF to ON, the brightness
  of the curve for the current time is applied (in the same command when the
  light is turned on from HomeKit).
* **Continuous adjustment**: while a light is on, the brightness follows the
  curve, using long native transitions (``light.turn_on`` ``transition``) and
  only when the difference is worth a command.

Manual changes suspend the automatic control of *that* light for a while
(2 h by default). How a change is classified:

=================================================  ==============================
Origin                                             Classification
=================================================  ==============================
command sent by this integration (own context,     ours: ignored
or value / transition range we asked for)
HomeKit brightness write (Home app, Siri, scenes)  manual → suspend
``light.turn_on`` with brightness by a *user*      manual → suspend
(``context.user_id``: UI, companion app, voice)
``light.turn_on`` with brightness by an            option: suspend (default) or
automation / script / scene / integration          keep control (``ignore``)
brightness change reported by the light's          manual → suspend (manufacturer
integration without any service call               app, wall dimmer, remote)
=================================================  ==============================
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import time
from typing import TYPE_CHECKING, Any

from homeassistant.components.light import ATTR_BRIGHTNESS
from homeassistant.const import STATE_ON
from homeassistant.core import CALLBACK_TYPE, Context, State, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .brightness_profiles import (
    AUTOMATIONS_IGNORE,
    E_AUTOMATIONS,
    E_MAX_STEP,
    E_THRESHOLD,
    F_CONTINUOUS,
    F_ENABLED,
    F_MODE,
    F_NIGHT_BEHAVIOUR,
    F_ON_TURN_ON,
    F_RESUME_ON_TURN_ON,
    F_SOLAR_RESPONSE,
    F_SUSPEND_MINUTES,
    F_TRANSITION,
    F_TURN_ON_TRANSITION,
    BrightnessTarget,
    EffectiveProfile,
    HardwareLimits,
    profile_layers,
)
from .device_library import get_library

if TYPE_CHECKING:
    from .accessory import LightAccessory

_LOGGER = logging.getLogger(__name__)

# A reported brightness within this many % of what we asked for is ours.
BRIGHTNESS_TOLERANCE = 3
# Extra time after a transition during which late reports are still ours.
TRANSITION_GRACE_SECONDS = 15.0
# A suspension younger than this when a light turns on was caused by that very
# turn on (e.g. ``light.turn_on`` with ``brightness_pct``): it is kept.
TURN_ON_MANUAL_WINDOW = 2.0

BRIGHTNESS_SERVICE_KEYS = frozenset(
    {"brightness", "brightness_pct", "brightness_step", "brightness_step_pct", "profile"}
)

SOURCE_HOMEKIT = "homekit"
SOURCE_USER = "home_assistant_user"
SOURCE_AUTOMATION = "home_assistant_automation"
SOURCE_EXTERNAL = "external"
SOURCE_SERVICE = "service"


def state_brightness_pct(state: State | None) -> int | None:
    """Brightness of a state in percent (None when off / unknown)."""
    if state is None or state.state != STATE_ON:
        return None
    value = state.attributes.get(ATTR_BRIGHTNESS)
    if value is None:
        return None
    return max(1, round(value / 255 * 100))


@dataclass(slots=True)
class ExpectedBrightness:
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


class LightBrightnessController:
    """Adaptive Brightness for one light (owned by its accessory)."""

    def __init__(self, accessory: LightAccessory) -> None:
        self.accessory = accessory
        self.hass = accessory.hass
        self.bridge = accessory.bridge
        self.entity_id = accessory.entity_id
        self.expected: ExpectedBrightness | None = None
        self.suspended_until: datetime | None = None
        self.suspend_reason: str | None = None
        self.suspend_source: str | None = None
        self.last_command_at: datetime | None = None
        self._suspended_at = 0.0  # monotonic; 0 for a suspension restored from disk
        self._resume_unsub: CALLBACK_TYPE | None = None
        self._accepted_contexts: deque[str] = deque(maxlen=32)
        self._restore_suspension()

    # ---------------------------------------------------------------- config

    @property
    def profile(self) -> EffectiveProfile:
        """Effective profile (individual > room > global)."""
        return self.bridge.brightness_profile(self.entity_id)

    @property
    def active(self) -> bool:
        """Adaptive Brightness manages this light (master switch + profile)."""
        return (
            self.bridge.brightness_enabled
            and self.accessory.caps.supports_brightness
            and bool(self.profile[F_ENABLED])
        )

    @property
    def suspended(self) -> bool:
        """Automatic control is suspended after a manual change."""
        return self.suspended_until is not None and dt_util.utcnow() < self.suspended_until

    @property
    def controlling(self) -> bool:
        """Active and not suspended."""
        return self.active and not self.suspended

    def _hardware(self) -> tuple[HardwareLimits | None, bool]:
        """Hardware limits (device library) and whether the light is in white."""
        library = get_library(self.hass)
        if library is None:
            return None, True
        return library.limits(self.entity_id), library.white_mode(self.entity_id)

    def compute_target(
        self, now: datetime | None = None, profile: EffectiveProfile | None = None
    ) -> BrightnessTarget:
        """Target brightness now (sun position, profile, hardware)."""
        hardware, white = self._hardware()
        conditions = self.bridge.brightness_conditions(now)
        return (profile or self.profile).target(conditions, hardware, white)

    def target_pct(self, now: datetime | None = None) -> int:
        """Final target brightness (%)."""
        return self.compute_target(now).final

    def _threshold(self) -> int:
        return int(self.bridge.brightness_engine[E_THRESHOLD])

    # ------------------------------------------------------------ transitions

    def in_transition(self) -> bool:
        """One of our brightness transitions is running."""
        return self.expected is not None and self.expected.in_transition()

    def transition_target(self) -> int | None:
        """Brightness we are fading to, if a transition is running."""
        return self.expected.target_pct if self.in_transition() else None

    def record_command(self, start_pct: int | None, target_pct: int, duration: float) -> None:
        """Remember a brightness command (sent by the accessory)."""
        self.expected = ExpectedBrightness(
            start_pct if start_pct is not None else target_pct,
            target_pct,
            time.monotonic(),
            duration,
        )
        self.last_command_at = dt_util.utcnow()

    def is_own_state(self, state: State) -> bool:
        """The brightness reported in ``state`` comes from our commands."""
        if self.bridge.is_own_context(state.context):
            return True
        if state.context is not None and state.context.id in self._accepted_contexts:
            return True
        pct = state_brightness_pct(state)
        return pct is not None and self.expected is not None and self.expected.matches(pct)

    # -------------------------------------------------------------- suspension

    def suspend(self, reason: str, source: str, minutes: float | None = None) -> None:
        """Stop controlling this light for a while."""
        if not self.active:
            return
        minutes = float(self.profile[F_SUSPEND_MINUTES] if minutes is None else minutes)
        if minutes <= 0:
            return
        self.suspended_until = dt_util.utcnow() + timedelta(minutes=minutes)
        self._suspended_at = time.monotonic()
        self.suspend_reason, self.suspend_source = reason, source
        self.expected = None
        self._schedule_resume()
        self._persist()
        _LOGGER.info(
            "%s: Adaptive Brightness suspended for %s min (%s)", self.entity_id, minutes, reason
        )
        self.accessory.dispatch()

    def resume(self, reason: str, apply: bool = True) -> None:
        """Resume automatic control now."""
        was_suspended = self.suspended_until is not None
        self.suspended_until = None
        self.suspend_reason = self.suspend_source = None
        if self._resume_unsub:
            self._resume_unsub()
            self._resume_unsub = None
        if was_suspended:
            self._persist()
            _LOGGER.info("%s: Adaptive Brightness resumed (%s)", self.entity_id, reason)
        if apply:
            self.async_continuous_update(force=True)
        self.accessory.dispatch()

    def _schedule_resume(self) -> None:
        if self._resume_unsub:
            self._resume_unsub()
        assert self.suspended_until is not None
        delay = max(0.0, (self.suspended_until - dt_util.utcnow()).total_seconds())

        @callback
        def _expired(_now: Any) -> None:
            self._resume_unsub = None
            self.resume("suspension expired")

        self._resume_unsub = async_call_later(self.hass, delay, _expired)

    def _persist(self) -> None:
        data = None
        if self.suspended_until is not None:
            data = {
                "until": self.suspended_until.isoformat(),
                "reason": self.suspend_reason,
                "source": self.suspend_source,
            }
        self.bridge.storage.set_brightness_suspension(self.entity_id, data)

    def _restore_suspension(self) -> None:
        data = self.bridge.storage.get_brightness_suspension(self.entity_id)
        if not data:
            return
        until = dt_util.parse_datetime(str(data.get("until")))
        if until is None or until <= dt_util.utcnow():
            self.bridge.storage.set_brightness_suspension(self.entity_id, None)
            return
        self.suspended_until = until
        self.suspend_reason = data.get("reason")
        self.suspend_source = data.get("source")
        self._schedule_resume()

    @callback
    def async_shutdown(self) -> None:
        """Cancel timers."""
        if self._resume_unsub:
            self._resume_unsub()
            self._resume_unsub = None

    # ------------------------------------------------------- events: HomeKit

    def homekit_brightness_written(self) -> None:
        """The Home app / Siri / a HomeKit scene set the brightness."""
        if self.active:
            self.suspend("brightness changed in HomeKit", SOURCE_HOMEKIT)

    def turn_on_brightness(self) -> int | None:
        """Brightness to send with a turn-on command, if any."""
        if not self.controlling or not self.profile[F_ON_TURN_ON]:
            return None
        return self.target_pct()

    # ---------------------------------------------- events: Home Assistant

    def service_called(self, context: Context) -> None:
        """``light.turn_on`` with brightness data, not sent by us."""
        if not self.active:
            return
        if context.user_id is not None:
            self.suspend("brightness changed from Home Assistant", SOURCE_USER)
        elif self.bridge.brightness_engine[E_AUTOMATIONS] == AUTOMATIONS_IGNORE:
            # Keep control; the resulting state change is not a manual change.
            self._accepted_contexts.append(context.id)
        else:
            self.suspend("brightness set by an automation", SOURCE_AUTOMATION)

    def turned_off(self) -> None:
        """The light went OFF."""
        self.expected = None

    def light_turning_on(self) -> None:
        """The light is being turned on: end a suspension (if configured).

        Done at the turn on itself (not when the light goes off), so it also
        works when the light was switched off while Home Assistant was not
        watching (restart, power cut). A suspension created by this very turn
        on (manual brightness given with it) is kept.
        """
        if (
            self.suspended_until is not None
            and self.active
            and self.profile[F_RESUME_ON_TURN_ON]
            and time.monotonic() - self._suspended_at > TURN_ON_MANUAL_WINDOW
        ):
            self.resume("light turned on", apply=False)

    def state_changed_while_on(self, old: State, new: State) -> None:
        """Brightness changed while the light stayed on: ours or manual?"""
        if not self.active or self.suspended or not self.bridge.detect_external_changes:
            return
        old_pct, new_pct = state_brightness_pct(old), state_brightness_pct(new)
        if new_pct is None or old_pct == new_pct or self.is_own_state(new):
            return
        self.suspend("brightness changed outside Home Assistant", SOURCE_EXTERNAL)

    def turned_on_target(self, state: State) -> int | None:
        """The light went OFF → ON: brightness to apply (None: nothing)."""
        self.light_turning_on()
        target = self.turn_on_brightness()
        if target is None:
            return None
        current = state_brightness_pct(state)
        if current is not None and abs(current - target) < max(1, self._threshold()):
            self.record_command(current, target, 0)
            return None
        return target

    @property
    def turn_on_transition(self) -> float:
        """Transition used when applying the brightness at turn on."""
        return float(self.profile[F_TURN_ON_TRANSITION])

    # ----------------------------------------------------------- continuous

    @callback
    def async_continuous_update(self, force: bool = False) -> None:
        """Follow the curve while the light is on (called by the bridge tick)."""
        if not self.controlling:
            return
        profile = self.profile
        if not profile[F_CONTINUOUS]:
            return
        state = self.hass.states.get(self.entity_id)
        current = state_brightness_pct(state)
        if current is None:
            return  # off or unavailable: nothing to do
        target = self.compute_target(profile=profile).final
        if self.in_transition() and self.transition_target() == target and not force:
            return  # already fading there
        if abs(target - current) < self._threshold():
            return
        new = target
        transition = float(profile[F_TRANSITION])
        if not self.accessory.caps.supports_transition:
            # No native fade: move by small steps to avoid visible jumps.
            step = int(self.bridge.brightness_engine[E_MAX_STEP])
            new = current + max(-step, min(step, target - current))
            transition = 0
        self.accessory.send_brightness(new, transition, start_pct=current)

    # ------------------------------------------------------------ reporting

    def status(self) -> dict[str, Any]:
        """State for entities / diagnostics."""
        profile = self.profile
        target = self.compute_target(profile=profile)
        return {
            "active": self.active,
            "controlling": self.controlling,
            "suspended": self.suspended,
            "suspended_until": self.suspended_until.isoformat() if self.suspended else None,
            "suspend_reason": self.suspend_reason if self.suspended else None,
            "level": profile.level,
            "area_id": profile.area_id,
            "sources": profile.sources,
            "brightness_on_turn_on": profile[F_ON_TURN_ON],
            "continuous_adjustment": profile[F_CONTINUOUS],
            "transition": profile[F_TRANSITION],
            "min_brightness": profile.min_brightness,
            "max_brightness": profile.max_brightness,
            "factor": profile.factor,
            "curve_value": round(target.base, 1),  # base value (name kept from 0.6)
            "mode": profile[F_MODE],
            "base_source": target.source,
            "sun_elevation": target.sun.elevation if target.sun else None,
            "sun_azimuth": target.sun.azimuth if target.sun else None,
            "sun_source": target.sun.source if target.sun else None,
            "daylight": round(target.daylight_effective, 3),
            "night_weight": round(target.night_weight, 3),
            "solar_response": profile[F_SOLAR_RESPONSE],
            "night_behaviour": profile[F_NIGHT_BEHAVIOUR],
            "computation": target.as_dict(),
            "profiles": profile_layers(
                self.bridge.brightness_config, self.entity_id, profile.area_id
            ),
            "function": profile.function,
            "calibration": profile.values["calibration"],
            "calibrated": target.calibrated,
            "estimated_lumens": target.estimated_lumens,
            "calibration_notes": target.notes,
            "target": target.final,
            "current": state_brightness_pct(self.hass.states.get(self.entity_id)),
            "curve": profile.curve.to_config(),
        }
