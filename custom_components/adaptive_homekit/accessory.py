# SPDX-License-Identifier: GPL-3.0-or-later
"""HomeKit Lightbulb accessory bound to a Home Assistant light entity."""

from __future__ import annotations

from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_BRIGHTNESS_PCT,
    ATTR_COLOR_MODE,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ATTR_TRANSITION,
    DOMAIN as LIGHT_DOMAIN,
    ColorMode,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Context, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from homeassistant.util.color import (
    color_temperature_kelvin_to_mired,
    color_temperature_mired_to_kelvin,
    color_temperature_to_hs,
)
from pyhap.accessory import Accessory
from pyhap.characteristic import Characteristic
from pyhap.const import CATEGORY_LIGHTBULB

from .adaptive_brightness import LightBrightnessController
from .adaptive_lighting import (
    AdaptiveLightingController,
    InvalidTransitionRequest,
    MalformedTransitionRequest,
)
from .capabilities import LightCapabilities
from .const import MANUFACTURER, SIGNAL_LIGHT_UPDATED
from .helpers import homekit_safe_name
from .interventions import (
    KIND_BRIGHTNESS,
    KIND_COLOUR,
    CommandTracker,
    ManualChange,
    external_brightness_change,
    external_colour_change,
    from_homekit,
    hue_distance,
    state_brightness_pct,
)

if TYPE_CHECKING:
    from .bridge import AdaptiveHomeKitBridge

_LOGGER = logging.getLogger(__name__)

CHAR_ON = "On"
CHAR_BRIGHTNESS = "Brightness"
CHAR_COLOR_TEMPERATURE = "ColorTemperature"
CHAR_HUE = "Hue"
CHAR_SATURATION = "Saturation"
CHAR_ACTIVE_TRANSITION_COUNT = "ActiveTransitionCount"
CHAR_TRANSITION_CONTROL = "TransitionControl"
CHAR_SUPPORTED_TRANSITION = "SupportedTransitionConfiguration"

# Delay before re-applying Adaptive Lighting after a brightness change
# coming from outside HomeKit (coalesces dimmer bursts).
BRIGHTNESS_REAPPLY_DELAY = 0.4


class LightAccessory(Accessory):
    """A Lightbulb with full Adaptive Lighting support."""

    category = CATEGORY_LIGHTBULB

    def __init__(
        self,
        bridge: AdaptiveHomeKitBridge,
        caps: LightCapabilities,
        aid: int,
        iid_manager: Any,
    ) -> None:
        super().__init__(
            bridge.driver, homekit_safe_name(caps.name), aid=aid, iid_manager=iid_manager
        )
        self.hass: HomeAssistant = bridge.hass
        self.bridge = bridge
        self.caps = caps
        self.entity_id = caps.entity_id
        # Commands sent to the light (shared by both engines, see interventions.py).
        self.commands = CommandTracker(bridge.is_own_context)
        self._update_unsub: CALLBACK_TYPE | None = None
        self._brightness_unsub: CALLBACK_TYPE | None = None
        self._last_state: State | None = None
        self._stopped = False
        self._started = False
        # Automatic commands not completed yet, and updates waiting for them.
        self._automatic_inflight = 0
        self._deferred: set[str] = set()
        self._dispatch_pending = False
        self._replay: tuple[str, dict[str, Any]] | None = None
        self.last_disable_reason: str | None = None
        # Diagnostics: last command sent and last error (never the entity id).
        self.last_command: dict[str, Any] | None = None
        self.last_command_at: datetime | None = None
        self.last_error: str | None = None
        self.last_error_at: datetime | None = None

        self.set_info_service(
            firmware_revision=bridge.version,
            manufacturer=MANUFACTURER,
            model="Adaptive Lightbulb",
            serial_number=self.entity_id,
        )

        chars = []
        if caps.supports_brightness:
            chars.append(CHAR_BRIGHTNESS)
        if caps.exposes_color_temp:
            chars.append(CHAR_COLOR_TEMPERATURE)
        if caps.supports_color:
            chars.extend([CHAR_HUE, CHAR_SATURATION])
        if caps.offers_adaptive_lighting:
            chars.extend(
                [
                    CHAR_ACTIVE_TRANSITION_COUNT,
                    CHAR_TRANSITION_CONTROL,
                    CHAR_SUPPORTED_TRANSITION,
                ]
            )
        self.service = self.add_preload_service("Lightbulb", chars)
        self.service.setter_callback = self._on_homekit_set

        self.char_on: Characteristic = self.service.get_characteristic(CHAR_ON)
        self.char_brightness: Characteristic | None = None
        self.char_color_temp: Characteristic | None = None
        self.char_hue: Characteristic | None = None
        self.char_saturation: Characteristic | None = None
        if caps.supports_brightness:
            self.char_brightness = self.service.get_characteristic(CHAR_BRIGHTNESS)
            self.char_brightness.set_value(100, should_notify=False)
        if caps.exposes_color_temp:
            self.char_color_temp = self.service.get_characteristic(CHAR_COLOR_TEMPERATURE)
            self.char_color_temp.override_properties(
                {"minValue": caps.min_mired, "maxValue": caps.max_mired}
            )
            self.char_color_temp.set_value(caps.min_mired, should_notify=False)
        if caps.supports_color:
            self.char_hue = self.service.get_characteristic(CHAR_HUE)
            self.char_saturation = self.service.get_characteristic(CHAR_SATURATION)

        self.adaptive: AdaptiveLightingController | None = None
        if caps.offers_adaptive_lighting:
            assert self.char_brightness is not None and self.char_color_temp is not None
            self.adaptive = AdaptiveLightingController(
                brightness_iid=lambda: self.iid_manager.get_iid(self.char_brightness),
                temperature_iid=lambda: self.iid_manager.get_iid(self.char_color_temp),
                valid_iids=self._service_iids,
                on_state_change=self._on_adaptive_state_change,
                min_mired=caps.min_mired,
                max_mired=caps.max_mired,
                temperature_adjustment=caps.temperature_offset,
            )
            self.char_active_count = self.service.get_characteristic(CHAR_ACTIVE_TRANSITION_COUNT)
            self.char_active_count.set_value(0, should_notify=False)
            self.char_transition_control = self.service.get_characteristic(CHAR_TRANSITION_CONTROL)
            self.char_transition_control.getter_callback = self.adaptive.read_control
            self.char_transition_control.setter_callback = self._on_transition_control
            supported = self.service.get_characteristic(CHAR_SUPPORTED_TRANSITION)
            supported.getter_callback = self.adaptive.supported_configuration

        # Adaptive Brightness (independent from Adaptive Lighting).
        self.brightness: LightBrightnessController | None = (
            LightBrightnessController(self) if caps.supports_brightness else None
        )

    # ----------------------------------------------------------------- helpers

    def _service_iids(self) -> set[int]:
        return {self.iid_manager.get_iid(char) for char in self.service.characteristics}

    @property
    def adaptive_active(self) -> bool:
        """Return True when Adaptive Lighting is enabled for this light."""
        return self.adaptive is not None and self.adaptive.active

    @property
    def _active_adaptive(self) -> AdaptiveLightingController | None:
        """The Adaptive Lighting controller, only while it is enabled."""
        return self.adaptive if self.adaptive is not None and self.adaptive.active else None

    def _dispatch(self) -> None:
        """This light changed: its own entities now, the summaries coalesced."""
        self.dispatch_light()
        self.bridge.async_summary_changed()

    def dispatch(self) -> None:
        """Tell the entities that something changed."""
        self._dispatch()

    def dispatch_light(self) -> None:
        """Tell this light's own entities that something changed.

        Coalesced within one event loop iteration: a state change, the command
        it triggers and that command's result refresh the entities once.
        """
        if self._dispatch_pending:
            return
        self._dispatch_pending = True
        self.hass.loop.call_soon(self._async_dispatch_light)

    @callback
    def _async_dispatch_light(self) -> None:
        self._dispatch_pending = False
        async_dispatcher_send(
            self.hass, SIGNAL_LIGHT_UPDATED.format(self.bridge.entry_id, self.entity_id)
        )

    def _mired_to_kelvin(self, mired: int) -> int:
        kelvin = color_temperature_mired_to_kelvin(max(1, mired))
        return max(self.caps.min_kelvin, min(self.caps.max_kelvin, kelvin))

    def _current_brightness_pct(self) -> int:
        if self.char_brightness is None:
            return 100
        if fading_to := self.commands.brightness_target:
            # Adaptive Lighting follows the brightness the light is fading to.
            return fading_to
        return int(self.char_brightness.value or 0)

    def _light_is_on(self) -> bool:
        state = self.hass.states.get(self.entity_id)
        return state is not None and state.state == STATE_ON

    def _color_params_for_mired(self, mired: int) -> dict[str, Any]:
        """Service data for a colour temperature (emulated with hue/saturation if needed)."""
        kelvin = self._mired_to_kelvin(mired)
        if self.caps.supports_color_temp:
            return {ATTR_COLOR_TEMP_KELVIN: kelvin}
        hue, sat = color_temperature_to_hs(kelvin)
        return {ATTR_HS_COLOR: (round(hue, 2), round(sat, 2))}

    def _record_colour(self, params: dict[str, Any], duration: float = 0.0) -> None:
        self.commands.record_colour(
            params.get(ATTR_COLOR_TEMP_KELVIN), params.get(ATTR_HS_COLOR), duration
        )

    def apply_manual_changes(self, changes: list[ManualChange]) -> None:
        """React to manual changes: AL turns off (colour), AB suspends (brightness)."""
        for change in changes:
            if change.kind == KIND_COLOUR:
                self.disable_adaptive_lighting(change.reason)
            elif change.kind == KIND_BRIGHTNESS and self.brightness is not None:
                self.brightness.manual_change(change)

    # ------------------------------------------------ automatic commands

    def automatic_busy(self) -> bool:
        """An automatic command of this light has not completed yet."""
        return self._automatic_inflight > 0

    def defer_automatic(self, kind: str) -> None:
        """Run an automatic update again once the running command ends."""
        self._deferred.add(kind)

    @callback
    def _async_run_deferred(self) -> None:
        kinds, self._deferred = self._deferred, set()
        if self._stopped or not kinds:
            return
        if "brightness" in kinds and self.brightness is not None:
            self.brightness.async_continuous_update()
        if "adaptive" in kinds and self.adaptive_active and self._light_is_on():
            self._apply_adaptive(reason="deferred")

    def _call_light(self, service: str, data: dict[str, Any], automatic: bool = False) -> None:
        """Call a light service with a context identifying us.

        ``automatic`` (Adaptive Lighting / Brightness) commands are counted so
        that a slow light never receives a new one before the last completes;
        user commands (HomeKit) are always sent at once and cancel what an
        automatic update was waiting to send.
        """
        context = Context()
        self.bridge.register_own_context(context)
        data = {ATTR_ENTITY_ID: self.entity_id, **data}
        if (
            service == SERVICE_TURN_ON
            and self.caps.supports_transition
            and self.bridge.transition > 0
            and ATTR_TRANSITION not in data
        ):
            data[ATTR_TRANSITION] = self.bridge.transition
        _LOGGER.debug("%s: light.%s %s", self.entity_id, service, data)
        self.last_command = {"service": service} | {
            k: v for k, v in data.items() if k != ATTR_ENTITY_ID
        }
        self.last_command_at = dt_util.utcnow()
        if automatic:
            self._automatic_inflight += 1
        else:
            self._deferred.clear()
            # An automatic command still running may reach the light after
            # this one (cloud lights, retries): the user's command is sent
            # again once it completes, so that the user always has the last word.
            self._replay = (service, data) if self._automatic_inflight else None
        self.hass.async_create_task(
            self._async_call_light(service, data, context, automatic),
            f"{self.entity_id} {service}",
            eager_start=True,
        )

    async def _async_call_light(
        self, service: str, data: dict[str, Any], context: Context, automatic: bool = False
    ) -> None:
        try:
            await self.hass.services.async_call(
                LIGHT_DOMAIN, service, data, blocking=True, context=context
            )
        except (HomeAssistantError, ValueError) as err:
            # Warn once per failure streak (an unreachable light is retried by
            # every adaptive update); the following failures go to debug.
            log = _LOGGER.debug if self.last_error else _LOGGER.warning
            log("%s: light.%s failed: %s", self.entity_id, service, err)
            self.last_error = f"light.{service}: {err}"
            self.last_error_at = dt_util.utcnow()
        else:
            if self.last_error:
                _LOGGER.info("%s: commands succeed again", self.entity_id)
            self.last_error = None
        finally:
            if automatic:
                self._automatic_inflight -= 1
                if not self._automatic_inflight and self._replay and not self._stopped:
                    replay, self._replay = self._replay, None
                    _LOGGER.debug("%s: user command sent again after a slow one", self.entity_id)
                    self._call_light(*replay)
                elif not self._automatic_inflight and self._deferred:
                    self.hass.loop.call_soon(self._async_run_deferred)
        self.dispatch_light()

    # ------------------------------------------------------- lifecycle (HAP)

    @callback
    def async_start(self, delay: float | None = None) -> None:
        """Sync the current state and resume Adaptive Lighting (idempotent)."""
        if self._started or self._stopped:
            return
        self._started = True
        state = self.hass.states.get(self.entity_id)
        if state is not None:
            # Only mirror the state here: the (staggered) tick below applies
            # the adaptive temperature, this is not a "light turned on" event.
            self._last_state = state
            if state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                self._sync_characteristics(state)
        if self.adaptive_active and self._update_unsub is None:
            # Restored after a restart: stagger the lights so that dozens of
            # them do not hit the same bridge (e.g. Hue) at the same instant.
            self._schedule_adaptive_update(0 if delay is None else delay)

    async def run(self) -> None:
        """Called by HAP-python when the driver starts."""
        self.async_start()

    async def stop(self) -> None:
        """Called by HAP-python when the driver stops."""
        self.async_shutdown()

    @callback
    def async_shutdown(self) -> None:
        """Cancel timers."""
        self._stopped = True
        if self._update_unsub:
            self._update_unsub()
            self._update_unsub = None
        if self._brightness_unsub:
            self._brightness_unsub()
            self._brightness_unsub = None
        if self.brightness is not None:
            self.brightness.async_shutdown()

    def restore_adaptive_lighting(self, data: dict[str, Any] | None) -> None:
        """Restore the persisted Adaptive Lighting transition after a restart."""
        if not data or self.adaptive is None:
            return
        if self.adaptive.restore(data):
            self.char_active_count.set_value(1, should_notify=False)
            _LOGGER.info("%s: Adaptive Lighting restored", self.entity_id)
        else:
            self.bridge.storage.set_transition(self.entity_id, None)

    # ----------------------------------------------------- HomeKit -> HA

    def _on_transition_control(self, value: str) -> str:
        """Write to the Adaptive Lighting control point (with write response)."""
        assert self.adaptive is not None
        try:
            return self.adaptive.handle_control_write(value)
        except MalformedTransitionRequest as err:
            _LOGGER.warning(
                "%s: malformed Adaptive Lighting request (%s); disabling", self.entity_id, err
            )
            self.disable_adaptive_lighting("malformed request")
            raise
        except InvalidTransitionRequest as err:
            _LOGGER.warning("%s: refused Adaptive Lighting request: %s", self.entity_id, err)
            raise

    def _on_homekit_set(self, values: dict[str, Any]) -> None:
        """Characteristics written from the Home app / Siri / HomeKit scenes."""
        _LOGGER.debug("%s: HomeKit set %s", self.entity_id, values)
        # HAP-python passes the raw values sent by the controller: iOS writes
        # booleans as 0 / 1, so never compare them with ``is True/False``.
        on_raw = values.get(CHAR_ON)
        on = None if on_raw is None else bool(on_raw)
        brightness = values.get(CHAR_BRIGHTNESS)
        mired = values.get(CHAR_COLOR_TEMPERATURE)
        hue = values.get(CHAR_HUE)
        saturation = values.get(CHAR_SATURATION)
        if all(v is None for v in (on, brightness, mired, hue, saturation)):
            return  # only the Adaptive Lighting control point was written

        colour_written = mired is not None or hue is not None or saturation is not None
        # Exactly like a native bulb: a manual colour write ends AL.
        self.apply_manual_changes(from_homekit(colour_written and self.adaptive_active, False))

        if on is False or (brightness == 0 and on is not True):
            self.commands.colour = None
            self._call_light(SERVICE_TURN_OFF, {})
            return

        params: dict[str, Any] = {}
        # A manual brightness suspends Adaptive Brightness.
        self.apply_manual_changes(from_homekit(False, bool(brightness)))
        if not brightness and on and not self._light_is_on():
            brightness = self._turn_on_brightness(params)
        if brightness:
            params[ATTR_BRIGHTNESS_PCT] = brightness
        self._homekit_colour(params, mired, hue, saturation, brightness)
        self._call_light(SERVICE_TURN_ON, params)

    def _turn_on_brightness(self, params: dict[str, Any]) -> int | None:
        """Turned on from HomeKit: Adaptive Brightness in the same command."""
        controller = self.brightness
        if controller is None:
            return None
        controller.light_turning_on()
        target = controller.turn_on_brightness()
        if target is not None:
            controller.record_command(None, target, controller.turn_on_transition)
            if self.caps.supports_transition:
                params[ATTR_TRANSITION] = controller.turn_on_transition
        return target

    def _homekit_colour(
        self,
        params: dict[str, Any],
        mired: Any,
        hue: Any,
        saturation: Any,
        brightness: int | None,
    ) -> None:
        """Colour of a HomeKit command: written, or Adaptive Lighting's for the brightness."""
        if mired is not None:
            params.update(self._color_params_for_mired(int(mired)))
            self._record_colour(params)
        elif hue is not None or saturation is not None:
            assert self.char_hue is not None and self.char_saturation is not None
            hs = (
                float(hue if hue is not None else self.char_hue.value or 0),
                float(saturation if saturation is not None else self.char_saturation.value or 0),
            )
            params[ATTR_HS_COLOR] = hs
            self.commands.record_colour(None, hs)
        elif (adaptive := self._active_adaptive) is not None:
            # Turning on or dimming: send the adaptive temperature for the new
            # brightness in the same command (no flash of the old colour).
            target = adaptive.compute_temperature(brightness or self._current_brightness_pct())
            if target is not None:
                params.update(self._color_params_for_mired(target))
                self._record_colour(params)
                self._update_color_characteristics(target, notify=False)

    # ----------------------------------------------------- HA -> HomeKit

    @callback
    def async_update_state(self, old_state: State | None, new_state: State | None) -> None:
        """Handle a state change of the light."""
        if new_state is None or self._stopped:
            return
        self.dispatch_light()
        if new_state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            self._last_state = new_state
            return  # keep the last known values; AL keeps running
        previous = old_state if old_state is not None else self._last_state
        self._last_state = new_state

        was_on = previous is not None and previous.state == STATE_ON
        is_on = new_state.state == STATE_ON

        if was_on and is_on and previous is not None:
            self.apply_manual_changes(self._reported_changes(previous, new_state))
        elif was_on and self.brightness is not None:
            self.brightness.turned_off()

        self._sync_characteristics(new_state)

        if not is_on:
            return
        if not was_on:
            self._turned_on(new_state)
        elif (
            self.adaptive_active
            and previous is not None
            and previous.attributes.get(ATTR_BRIGHTNESS)
            != new_state.attributes.get(ATTR_BRIGHTNESS)
        ):
            self._schedule_brightness_reapply()

    def _turned_on(self, state: State) -> None:
        """Turned on / reconnected outside HomeKit: apply the adaptive brightness
        and temperature immediately, in one command."""
        controller = self.brightness
        target = controller.turned_on_target(state) if controller is not None else None
        if controller is not None and target is not None:
            self.send_brightness(
                target, controller.turn_on_transition, start_pct=state_brightness_pct(state)
            )
        elif self.adaptive_active:
            self._apply_adaptive(reason="turned on")

    def _sync_characteristics(self, state: State) -> None:
        is_on = state.state == STATE_ON
        self.char_on.set_value(is_on)
        attrs = state.attributes
        if self.char_brightness is not None and (bri := attrs.get(ATTR_BRIGHTNESS)):
            # also while off when reported: the light comes back at this level
            self.char_brightness.set_value(max(1, round(bri / 255 * 100)))
        if not is_on:
            return

        # While AL is active, colour notifications are throttled to the
        # notify interval threshold requested by the controller.
        notify = not self.adaptive_active
        mode = attrs.get(ATTR_COLOR_MODE)
        if self.char_color_temp is not None and self.caps.supports_color_temp:
            if mode == ColorMode.COLOR_TEMP and (kelvin := attrs.get(ATTR_COLOR_TEMP_KELVIN)):
                mired = color_temperature_kelvin_to_mired(kelvin)
                self.char_color_temp.set_value(
                    max(self.caps.min_mired, min(self.caps.max_mired, mired)),
                    should_notify=notify,
                )
        if (
            self.char_hue is not None
            and self.char_saturation is not None
            and (hs := attrs.get(ATTR_HS_COLOR))
        ):
            self.char_hue.set_value(round(hs[0], 1), should_notify=notify)
            self.char_saturation.set_value(round(hs[1], 1), should_notify=notify)
            if self.caps.emulated and self.char_color_temp is not None and notify:
                # emulated lights have no real temperature; keep the
                # characteristic at its cool end when showing a colour
                self.char_color_temp.set_value(self.caps.min_mired, should_notify=False)

    # -------------------------------------------- manual change detection

    def _reported_changes(self, old: State, new: State) -> list[ManualChange]:
        """Changes reported by the light while it stayed on, not made by us.

        Changes made through Home Assistant services are caught earlier and
        more precisely when the service is called (see the bridge).
        """
        if not self.bridge.detect_external_changes:
            return []
        changes = []
        if self.adaptive_active and (
            change := external_colour_change(old, new, self.caps, self.commands)
        ):
            changes.append(change)
        if self.brightness is not None and self.brightness.controlling:
            if change := external_brightness_change(old, new, self.commands):
                changes.append(change)
        return changes

    # ------------------------------------------------ adaptive lighting loop

    def disable_adaptive_lighting(self, reason: str) -> None:
        """Turn Adaptive Lighting off (reflected in the Home app)."""
        if self.adaptive is not None and self.adaptive.disable(reason):
            self.last_disable_reason = reason
            _LOGGER.info("%s: Adaptive Lighting disabled (%s)", self.entity_id, reason)

    def _on_adaptive_state_change(self, event: str) -> None:
        """Called by the controller: enabled / updated / disabled."""
        assert self.adaptive is not None
        if event in ("enabled", "updated"):
            self.last_disable_reason = None
            self.char_active_count.set_value(1)
            self.bridge.storage.set_transition(self.entity_id, self.adaptive.serialize())
            _LOGGER.info("%s: Adaptive Lighting %s by HomeKit", self.entity_id, event)
            self._schedule_adaptive_update(0)
        else:
            self.char_active_count.set_value(0)
            self.bridge.storage.set_transition(self.entity_id, None)
            if self._update_unsub:
                self._update_unsub()
                self._update_unsub = None
            self.commands.colour = None
        self._dispatch()

    def _schedule_adaptive_update(self, delay: float) -> None:
        if self._update_unsub:
            self._update_unsub()
            self._update_unsub = None
        if self._stopped:
            return
        if delay <= 0:
            handle = self.hass.loop.call_soon(self._async_adaptive_tick)
            self._update_unsub = handle.cancel
            return
        self._update_unsub = async_call_later(self.hass, delay, self._async_adaptive_tick)

    @callback
    def _async_adaptive_tick(self, _now: Any = None) -> None:
        self._update_unsub = None
        if not self.adaptive_active:
            return
        self._apply_adaptive(reason="schedule", periodic=True)
        if (adaptive := self._active_adaptive) is not None:
            interval = min(3600.0, adaptive.update_interval_seconds)
            self._schedule_adaptive_update(interval)

    def _schedule_brightness_reapply(self) -> None:
        if self._brightness_unsub:
            self._brightness_unsub()

        @callback
        def _reapply(_now: Any) -> None:
            self._brightness_unsub = None
            if self.adaptive_active and self._light_is_on():
                self._apply_adaptive(reason="brightness changed")

        self._brightness_unsub = async_call_later(self.hass, BRIGHTNESS_REAPPLY_DELAY, _reapply)

    def _update_color_characteristics(self, mired: int, notify: bool) -> None:
        """Mirror the adaptive temperature in HomeKit (throttled events)."""
        assert self.char_color_temp is not None
        self.char_color_temp.set_value(mired, should_notify=notify)
        if self.char_hue is not None and self.char_saturation is not None:
            hue, sat = color_temperature_to_hs(self._mired_to_kelvin(mired))
            self.char_hue.set_value(round(hue, 1), should_notify=notify)
            self.char_saturation.set_value(round(sat, 1), should_notify=notify)

    def _apply_adaptive(self, reason: str, periodic: bool = False) -> None:
        """Compute the current adaptive temperature and apply it."""
        assert self.adaptive is not None
        target = self.adaptive.compute_temperature(self._current_brightness_pct())
        if target is None:
            self.disable_adaptive_lighting("end of transition curve")
            return
        notify = periodic and self.adaptive.should_notify()
        if notify:
            self.adaptive.mark_notified()
        self._update_color_characteristics(target, notify=notify)

        state = self.hass.states.get(self.entity_id)
        if state is None or state.state != STATE_ON:
            return  # applied as soon as the light turns on
        params = self._color_params_for_mired(target)
        duration = 0.0
        fading_to = self.commands.brightness_target
        if fading_to is not None:
            # An Adaptive Brightness fade is running: never interrupt it. Skip
            # if this temperature was already sent with it, otherwise send the
            # temperature together with the brightness target and the time
            # left, so both engines end up in one coherent command.
            if self.commands.same_colour(
                params.get(ATTR_COLOR_TEMP_KELVIN), params.get(ATTR_HS_COLOR)
            ):
                return
            duration = self.commands.brightness_remaining()
            params[ATTR_BRIGHTNESS_PCT] = fading_to
            if self.caps.supports_transition:
                params[ATTR_TRANSITION] = round(duration, 1)
        elif self._already_at(state, params):
            return
        if periodic and self.automatic_busy():
            self.defer_automatic("adaptive")  # slow light: recomputed when it answers
            return
        self._record_colour(params, duration)
        _LOGGER.debug("%s: adaptive update (%s) -> %s", self.entity_id, reason, params)
        self._call_light(SERVICE_TURN_ON, params, automatic=True)
        self._dispatch()

    def send_brightness(self, pct: int, transition: float, start_pct: int | None = None) -> None:
        """Send an Adaptive Brightness command (with the AL temperature)."""
        assert self.brightness is not None
        pct = max(1, min(100, int(pct)))
        params: dict[str, Any] = {ATTR_BRIGHTNESS_PCT: pct}
        duration = transition if self.caps.supports_transition else 0.0
        if self.caps.supports_transition:
            params[ATTR_TRANSITION] = transition
        self.brightness.record_command(start_pct, pct, duration)
        adaptive = self._active_adaptive
        if adaptive is not None and (mired := adaptive.compute_temperature(pct)) is not None:
            # One command for both engines: the temperature Apple's curve gives
            # for the new brightness, faded over the same transition.
            params.update(self._color_params_for_mired(mired))
            self._record_colour(params, duration)
            self._update_color_characteristics(mired, notify=False)
        _LOGGER.debug("%s: adaptive brightness -> %s", self.entity_id, params)
        self._call_light(SERVICE_TURN_ON, params, automatic=True)
        self._dispatch()

    def _already_at(self, state: State, params: dict[str, Any]) -> bool:
        """Skip commands that would not change anything (avoid traffic)."""
        attrs = state.attributes
        if (kelvin := params.get(ATTR_COLOR_TEMP_KELVIN)) is not None:
            if attrs.get(ATTR_COLOR_MODE) != ColorMode.COLOR_TEMP:
                return False
            current = attrs.get(ATTR_COLOR_TEMP_KELVIN)
            if not current:
                return False
            delta = abs(
                color_temperature_kelvin_to_mired(current)
                - color_temperature_kelvin_to_mired(kelvin)
            )
            return delta < self.bridge.min_mired_delta
        if (hs := params.get(ATTR_HS_COLOR)) is not None:
            current_hs = attrs.get(ATTR_HS_COLOR)
            if not current_hs:
                return False
            return hue_distance(current_hs[0], hs[0]) < 1 and abs(current_hs[1] - hs[1]) < 1
        return False

    # ------------------------------------------------------------- reporting

    def current_target_kelvin(self) -> int | None:
        """Adaptive colour temperature right now (for the UI)."""
        if (adaptive := self._active_adaptive) is None:
            return None
        target = adaptive.compute_temperature(self._current_brightness_pct())
        return None if target is None else self._mired_to_kelvin(target)

    def sync_state(self) -> str:
        """Synchronisation of the light with its adaptive targets."""
        state = self.hass.states.get(self.entity_id)
        if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return "unavailable"
        if self.last_error:
            return "error"
        controlled = self.adaptive_active or (
            self.brightness is not None and self.brightness.active
        )
        if not controlled:
            return "not_controlled"
        if state.state != STATE_ON:
            return "off"
        if self.brightness is not None and self.brightness.active and self.brightness.suspended:
            return "suspended"
        if self.commands.brightness_target is not None or self.commands.colour_adjusting():
            return "adjusting"
        return "in_sync"

    def diagnostics(self) -> dict[str, Any]:
        """Diagnostic data."""
        data: dict[str, Any] = {
            "aid": self.aid,
            "capabilities": self.caps.as_dict(),
            "iids": {
                char.display_name: self.iid_manager.get_iid(char)
                for char in self.service.characteristics
            },
            "adaptive_lighting_active": self.adaptive_active,
            "last_disable_reason": self.last_disable_reason,
            "current_target_kelvin": self.current_target_kelvin(),
            "adaptive_brightness": self.brightness.status() if self.brightness else None,
        }
        if self.adaptive is not None and self.adaptive.transition is not None:
            transition = self.adaptive.transition
            data["transition"] = {
                "start": transition.transition_start_millis,
                "end": transition.end_millis,
                "points": len(transition.transition_curve),
                "update_interval_ms": transition.update_interval,
                "notify_interval_ms": transition.notify_interval_threshold,
                "brightness_range": [
                    transition.min_brightness_value,
                    transition.max_brightness_value,
                ],
            }
        return data
