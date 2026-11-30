"""HomeKit Lightbulb accessory bound to a Home Assistant light entity."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
import time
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

from .adaptive_brightness import LightBrightnessController, state_brightness_pct
from .adaptive_lighting import (
    AdaptiveLightingController,
    InvalidTransitionRequest,
    MalformedTransitionRequest,
)
from .capabilities import COLOR_MODES_WITH_HS, LightCapabilities
from .const import (
    HUE_TOLERANCE,
    KELVIN_TOLERANCE_RATIO,
    MANUFACTURER,
    MIRED_TOLERANCE,
    OWN_COMMAND_GRACE_SECONDS,
    SATURATION_TOLERANCE,
    SIGNAL_LIGHT_UPDATED,
    SIGNAL_STATE_UPDATED,
)
from .helpers import homekit_safe_name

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


@dataclass(slots=True)
class ExpectedState:
    """What we asked the light to do (to recognise our own state updates)."""

    kelvin: int | None
    hs: tuple[float, float] | None
    sent_at: float  # monotonic
    duration: float = 0.0  # transition length of the command (seconds)


def _hue_distance(first: float, second: float) -> float:
    diff = abs(first - second) % 360
    return min(diff, 360 - diff)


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
        self._expected: ExpectedState | None = None
        self._update_unsub: CALLBACK_TYPE | None = None
        self._brightness_unsub: CALLBACK_TYPE | None = None
        self._last_state: State | None = None
        self._stopped = False
        self._started = False
        self.last_applied_kelvin: int | None = None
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

    def _dispatch(self) -> None:
        async_dispatcher_send(self.hass, SIGNAL_STATE_UPDATED.format(self.bridge.entry_id))

    def dispatch(self) -> None:
        """Tell the entities that something changed."""
        self._dispatch()

    def dispatch_light(self) -> None:
        """Tell this light's own entities that something changed."""
        async_dispatcher_send(
            self.hass, SIGNAL_LIGHT_UPDATED.format(self.bridge.entry_id, self.entity_id)
        )

    def _mired_to_kelvin(self, mired: int) -> int:
        kelvin = color_temperature_mired_to_kelvin(max(1, mired))
        return max(self.caps.min_kelvin, min(self.caps.max_kelvin, kelvin))

    def _current_brightness_pct(self) -> int:
        if self.char_brightness is None:
            return 100
        if self.brightness is not None and (fading_to := self.brightness.transition_target()):
            # Adaptive Lighting follows the brightness the light is fading to.
            return fading_to
        return int(self.char_brightness.value or 0)

    def _light_is_on(self) -> bool:
        state = self.hass.states.get(self.entity_id)
        return state is not None and state.state == STATE_ON

    def _color_params_for_mired(self, mired: int) -> tuple[dict[str, Any], ExpectedState]:
        kelvin = self._mired_to_kelvin(mired)
        if self.caps.supports_color_temp:
            return {ATTR_COLOR_TEMP_KELVIN: kelvin}, ExpectedState(kelvin, None, time.monotonic())
        hue, sat = color_temperature_to_hs(kelvin)
        hs = (round(hue, 2), round(sat, 2))
        return {ATTR_HS_COLOR: hs}, ExpectedState(None, hs, time.monotonic())

    def _call_light(self, service: str, data: dict[str, Any]) -> None:
        """Call a light service with a context identifying us."""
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
        self.hass.async_create_task(
            self._async_call_light(service, data, context),
            f"{self.entity_id} {service}",
            eager_start=True,
        )

    async def _async_call_light(self, service: str, data: dict[str, Any], context: Context) -> None:
        try:
            await self.hass.services.async_call(
                LIGHT_DOMAIN, service, data, blocking=True, context=context
            )
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.warning("%s: light.%s failed: %s", self.entity_id, service, err)
            self.last_error = f"light.{service}: {err}"
            self.last_error_at = dt_util.utcnow()
        else:
            self.last_error = None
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

        if (mired is not None or hue is not None or saturation is not None) and (
            self.adaptive_active
        ):
            # Exactly like a native bulb: a manual colour write ends AL.
            self.disable_adaptive_lighting("colour changed in HomeKit")

        if on is False or (brightness == 0 and on is not True):
            self._expected = None
            self._call_light(SERVICE_TURN_OFF, {})
            return

        params: dict[str, Any] = {}
        if brightness and self.brightness is not None:
            self.brightness.homekit_brightness_written()
        elif on and self.brightness is not None and not self._light_is_on():
            # Turned on from HomeKit: Adaptive Brightness in the same command.
            self.brightness.light_turning_on()
            if (target := self.brightness.turn_on_brightness()) is not None:
                brightness = target
                self.brightness.record_command(None, target, self.brightness.turn_on_transition)
                if self.caps.supports_transition:
                    params[ATTR_TRANSITION] = self.brightness.turn_on_transition
        if brightness:
            params[ATTR_BRIGHTNESS_PCT] = brightness
        if mired is not None:
            color, self._expected = self._color_params_for_mired(int(mired))
            params.update(color)
        elif hue is not None or saturation is not None:
            hs = (
                float(hue if hue is not None else self.char_hue.value or 0),
                float(saturation if saturation is not None else self.char_saturation.value or 0),
            )
            params[ATTR_HS_COLOR] = hs
            self._expected = ExpectedState(None, hs, time.monotonic())
        elif self.adaptive_active:
            # Turning on or dimming: send the adaptive temperature for the new
            # brightness in the same command (no flash of the old colour).
            target = self.adaptive.compute_temperature(
                brightness if brightness else self._current_brightness_pct()
            )
            if target is not None:
                color, self._expected = self._color_params_for_mired(target)
                params.update(color)
                self._update_color_characteristics(target, notify=False)
                self.last_applied_kelvin = params.get(ATTR_COLOR_TEMP_KELVIN)
        self._call_light(SERVICE_TURN_ON, params)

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

        if self.adaptive_active and is_on and was_on:
            self._detect_external_change(previous, new_state)
        if self.brightness is not None:
            if was_on and not is_on:
                self.brightness.turned_off()
            elif was_on and is_on:
                self.brightness.state_changed_while_on(previous, new_state)

        self._sync_characteristics(new_state)

        if not is_on:
            return
        if not was_on:
            # Turned on / reconnected outside HomeKit: apply the adaptive
            # brightness and temperature immediately, in one command.
            target = (
                self.brightness.turned_on_target(new_state) if self.brightness is not None else None
            )
            if target is not None:
                self.send_brightness(
                    target,
                    self.brightness.turn_on_transition,
                    start_pct=state_brightness_pct(new_state),
                )
            elif self.adaptive_active:
                self._apply_adaptive(reason="turned on")
        elif self.adaptive_active and previous.attributes.get(
            ATTR_BRIGHTNESS
        ) != new_state.attributes.get(ATTR_BRIGHTNESS):
            self._schedule_brightness_reapply()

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
        if self.char_hue is not None and (hs := attrs.get(ATTR_HS_COLOR)):
            self.char_hue.set_value(round(hs[0], 1), should_notify=notify)
            self.char_saturation.set_value(round(hs[1], 1), should_notify=notify)
            if self.caps.emulated and self.char_color_temp is not None and notify:
                # emulated lights have no real temperature; keep the
                # characteristic at its cool end when showing a colour
                self.char_color_temp.set_value(self.caps.min_mired, should_notify=False)

    # -------------------------------------------- manual change detection

    def _is_own_update(self, state: State) -> bool:
        if self.bridge.is_own_context(state.context):
            return True
        expected = self._expected
        if expected is None:
            return False
        attrs = state.attributes
        if expected.kelvin is not None and (kelvin := attrs.get(ATTR_COLOR_TEMP_KELVIN)):
            tolerance = max(KELVIN_TOLERANCE_RATIO * expected.kelvin, 30)
            if abs(kelvin - expected.kelvin) <= tolerance:
                return True
            mired_delta = abs(
                color_temperature_kelvin_to_mired(kelvin)
                - color_temperature_kelvin_to_mired(expected.kelvin)
            )
            if mired_delta <= MIRED_TOLERANCE:
                return True
        if expected.hs is not None and (hs := attrs.get(ATTR_HS_COLOR)):
            if (
                _hue_distance(hs[0], expected.hs[0]) <= HUE_TOLERANCE
                and abs(hs[1] - expected.hs[1]) <= SATURATION_TOLERANCE
            ):
                return True
        return False

    def _detect_external_change(self, old: State, new: State) -> None:
        """Disable AL when the colour was changed outside HomeKit.

        Changes made through Home Assistant services are caught earlier and
        more precisely by :meth:`AdaptiveHomeKitBridge._async_service_called`;
        this is the fallback for changes made with the manufacturer app or a
        physical remote, as reported by the integration of the light.
        """
        if not self.bridge.detect_external_changes:
            return
        old_attrs, new_attrs = old.attributes, new.attributes
        old_mode, new_mode = old_attrs.get(ATTR_COLOR_MODE), new_attrs.get(ATTR_COLOR_MODE)
        if self.caps.supports_color_temp:
            if new_mode in COLOR_MODES_WITH_HS and old_mode == ColorMode.COLOR_TEMP:
                if not self._is_own_update(new):
                    self.disable_adaptive_lighting("colour selected outside HomeKit")
                return
            if new_mode != ColorMode.COLOR_TEMP:
                return
            if old_attrs.get(ATTR_COLOR_TEMP_KELVIN) == new_attrs.get(ATTR_COLOR_TEMP_KELVIN):
                return
        else:  # emulated
            if new_mode == ColorMode.COLOR_TEMP and old_mode != ColorMode.COLOR_TEMP:
                if not self._is_own_update(new):
                    self.disable_adaptive_lighting("white mode selected outside HomeKit")
                return
            if old_attrs.get(ATTR_HS_COLOR) == new_attrs.get(ATTR_HS_COLOR):
                return
        if self._is_own_update(new):
            return
        expected = self._expected
        if expected and (
            time.monotonic() - expected.sent_at < OWN_COMMAND_GRACE_SECONDS + expected.duration
        ):
            # The light may report intermediate values during a transition.
            return
        self.disable_adaptive_lighting("colour changed outside HomeKit")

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
            self._expected = None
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
        if self.adaptive_active:
            interval = min(3600.0, self.adaptive.update_interval_seconds)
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
        if self.char_hue is not None:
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
        params, expected = self._color_params_for_mired(target)
        fading_to = self.brightness.transition_target() if self.brightness is not None else None
        if fading_to is not None:
            # An Adaptive Brightness fade is running: never interrupt it. Skip
            # if this temperature was already sent with it, otherwise send the
            # temperature together with the brightness target and the time
            # left, so both engines end up in one coherent command.
            if self._expected is not None and (
                self._expected.kelvin == params.get(ATTR_COLOR_TEMP_KELVIN)
                and self._expected.hs == params.get(ATTR_HS_COLOR)
            ):
                return
            remaining = self.brightness.expected.remaining()
            params[ATTR_BRIGHTNESS_PCT] = fading_to
            if self.caps.supports_transition:
                params[ATTR_TRANSITION] = round(remaining, 1)
            expected.duration = remaining
        elif self._already_at(state, params):
            return
        self._expected = expected
        self.last_applied_kelvin = params.get(ATTR_COLOR_TEMP_KELVIN)
        _LOGGER.debug("%s: adaptive update (%s) -> %s", self.entity_id, reason, params)
        self._call_light(SERVICE_TURN_ON, params)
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
        if self.adaptive_active and (mired := self.adaptive.compute_temperature(pct)) is not None:
            # One command for both engines: the temperature Apple's curve gives
            # for the new brightness, faded over the same transition.
            color, expected = self._color_params_for_mired(mired)
            expected.duration = duration
            params.update(color)
            self._expected = expected
            self.last_applied_kelvin = params.get(ATTR_COLOR_TEMP_KELVIN)
            self._update_color_characteristics(mired, notify=False)
        _LOGGER.debug("%s: adaptive brightness -> %s", self.entity_id, params)
        self._call_light(SERVICE_TURN_ON, params)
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
            return _hue_distance(current_hs[0], hs[0]) < 1 and abs(current_hs[1] - hs[1]) < 1
        return False

    # ------------------------------------------------------------- reporting

    def current_target_kelvin(self) -> int | None:
        """Adaptive colour temperature right now (for the UI)."""
        if not self.adaptive_active:
            return None
        target = self.adaptive.compute_temperature(self._current_brightness_pct())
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
        if self.brightness is not None and self.brightness.in_transition():
            return "adjusting"
        if self._expected is not None and (
            time.monotonic() - self._expected.sent_at < self._expected.duration
        ):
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


AccessoryFactory = Callable[[LightCapabilities, int], LightAccessory]
