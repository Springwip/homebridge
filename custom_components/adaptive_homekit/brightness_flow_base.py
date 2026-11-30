# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive Brightness screens: shared helpers, selectors and texts.

The screens live in the integration's existing configuration UI (Settings →
Devices & services → Adaptive HomeKit Bridge → Configure → Adaptive
Brightness), so there is no second configuration system. Curves are edited as
text points and shown as SVG charts rendered by the integration's view.
"""

from __future__ import annotations

import copy
from typing import Any
from urllib.parse import quote

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import area_registry as ar, selector
from homeassistant.util import dt as dt_util
import probatio

from .brightness_curve import BrightnessCurve, CurveError
from .brightness_labels import label, language
from .brightness_profiles import (
    BASE_SOLAR,
    C_FUNCTIONS,
    C_GLOBAL,
    C_LIGHTS,
    C_ROOMS,
    F_AREA,
    F_CALIBRATION,
    F_CONTINUOUS,
    F_CURVE,
    F_DAY,
    F_DAYLIGHT_SENSITIVITY,
    F_ENABLED,
    F_EVENING,
    F_EXPOSURE,
    F_LUX_FULL,
    F_LUX_PLACEMENT,
    F_LUX_SENSOR,
    F_MAX,
    F_MIN,
    F_MODE,
    F_NIGHT,
    F_NIGHT_BEHAVIOUR,
    F_NIGHT_END,
    F_NIGHT_RAMP,
    F_NIGHT_START,
    F_ON_TURN_ON,
    F_ORIENTATION,
    F_REFERENCE_LUMENS,
    F_SOLAR_RESPONSE,
    F_SUSPEND_MINUTES,
    F_TRANSITION,
    F_TURN_ON_TRANSITION,
    F_WINDOWS,
    MODES,
    NIGHT_BEHAVIOURS,
    BrightnessTarget,
    EffectiveProfile,
)
from .const import CONF_ENTITIES, DOMAIN
from .device_library import get_library
from .options import brightness_config, with_brightness_config
from .solar import EXPOSURES, LUX_PLACEMENTS, ORIENTATIONS, SOURCE_LUX

K_POINTS = "points"
K_PREVIEW = "preview"
K_RESET = "reset"
K_CUSTOM_CURVE = "custom_curve"
K_ROOM = "room"
K_LIGHT = "light"
K_ACCEPT = "accept_suggestions"
INHERIT, ON, OFF = "inherit", "on", "off"
AUTO = "auto"
UNKNOWN = "unknown"
K_FUNCTION = "function_profile"
FUNCTION_NONE = "none"
LEVEL_ROOM_UI, LEVEL_FUNCTION_UI, LEVEL_LIGHT_UI = "room", "function", "light"

TRISTATE = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[INHERIT, ON, OFF],
        translation_key="tristate",
        mode=selector.SelectSelectorMode.LIST,
    )
)
POINTS = selector.TextSelector(selector.TextSelectorConfig(multiline=True))
TIME = selector.TimeSelector()

# Which settings each level offers (the resolution rules are in brightness_profiles).
_TRISTATES = (F_ENABLED, F_ON_TURN_ON, F_CONTINUOUS, F_CALIBRATION)
_ENGINE_NUMBERS = (F_TRANSITION, F_TURN_ON_TRANSITION, F_SUSPEND_MINUTES, F_REFERENCE_LUMENS)
LEVEL_UI: dict[str, dict[str, tuple[str, ...]]] = {
    LEVEL_ROOM_UI: {
        "tristate": (*_TRISTATES, F_WINDOWS),
        "select": (F_MODE, F_ORIENTATION, F_EXPOSURE, F_LUX_PLACEMENT),
        "entity": (F_LUX_SENSOR,),
        "number": (
            F_LUX_FULL,
            F_EVENING,
            F_DAY,
            F_NIGHT,
            F_NIGHT_RAMP,
            F_MIN,
            F_MAX,
            F_DAYLIGHT_SENSITIVITY,
            *_ENGINE_NUMBERS,
        ),
        "time": (F_NIGHT_START, F_NIGHT_END),
    },
    LEVEL_FUNCTION_UI: {
        "tristate": _TRISTATES,
        "select": (F_MODE, F_NIGHT_BEHAVIOUR),
        "number": (F_MIN, F_MAX, F_SOLAR_RESPONSE, *_ENGINE_NUMBERS),
        "time": (),
    },
    LEVEL_LIGHT_UI: {
        "tristate": _TRISTATES,
        "select": (F_MODE, F_NIGHT_BEHAVIOUR),
        "number": (F_EVENING, F_DAY, F_NIGHT, F_MIN, F_MAX, F_SOLAR_RESPONSE, *_ENGINE_NUMBERS),
        "time": (),
    },
}
# Select fields: options and the value meaning "not set here".
SELECT_OPTIONS: dict[str, tuple[tuple[str, ...], str]] = {
    F_MODE: (MODES, INHERIT),
    F_NIGHT_BEHAVIOUR: (NIGHT_BEHAVIOURS, INHERIT),
    F_EXPOSURE: (EXPOSURES, INHERIT),
    F_ORIENTATION: (tuple(ORIENTATIONS), UNKNOWN),
    F_LUX_PLACEMENT: (LUX_PLACEMENTS, AUTO),
}
LUX_SENSOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain="sensor", device_class="illuminance")
)


def number_selector(
    minimum: float, maximum: float, step: float, unit: str
) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            unit_of_measurement=unit,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


PERCENT = number_selector(1, 100, 1, "%")
SHARE = number_selector(0, 100, 5, "%")
SECONDS = number_selector(0, 3600, 0.5, "s")
MINUTES = number_selector(0, 1440, 1, "min")
NUMBER_SELECTORS = {
    F_MIN: PERCENT,
    F_MAX: PERCENT,
    F_TRANSITION: SECONDS,
    F_TURN_ON_TRANSITION: SECONDS,
    F_SUSPEND_MINUTES: MINUTES,
    F_REFERENCE_LUMENS: number_selector(10, 20000, 10, "lm"),
    F_EVENING: PERCENT,
    F_DAY: PERCENT,
    F_NIGHT: PERCENT,
    F_NIGHT_RAMP: number_selector(0, 360, 5, "min"),
    F_DAYLIGHT_SENSITIVITY: SHARE,
    F_SOLAR_RESPONSE: SHARE,
    F_LUX_FULL: number_selector(20, 200000, 10, "lx"),
}


def select_selector(field: str, with_unset: bool = True) -> selector.SelectSelector:
    options, unset = SELECT_OPTIONS[field]
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=([unset] if with_unset else []) + list(options), translation_key=field
        )
    )


def hhmm(value: Any) -> str | None:
    """'22:30:00' (time selector) → '22:30'."""
    if value in (None, ""):
        return None
    parts = str(value).split(":")
    return f"{int(parts[0]):02d}:{int(parts[1]):02d}" if len(parts) >= 2 else None


def _to_tristate(value: Any) -> str:
    return INHERIT if value is None else (ON if value else OFF)


def _from_tristate(value: str) -> bool | None:
    return None if value in (None, INHERIT) else value == ON


class BrightnessFlowBase:
    """Helpers shared by the Adaptive Brightness screens (mixed into the OptionsFlow)."""

    _ab_room: str | None = None
    _ab_light: str | None = None
    _ab_function: str = "main"

    # ----------------------------------------------------------------- helpers

    def _ab_config(self) -> dict[str, Any]:
        options = self.config_entry.options  # type: ignore[attr-defined]
        config = copy.deepcopy(brightness_config(options))
        for key in (C_GLOBAL, C_ROOMS, C_FUNCTIONS, C_LIGHTS):
            config.setdefault(key, {})
        return config

    def _ab_save(self, config: dict[str, Any]) -> ConfigFlowResult:
        options = with_brightness_config(self.config_entry.options, config)  # type: ignore[attr-defined]
        return self.async_create_entry(data=options)  # type: ignore[attr-defined]

    def _ab_bridge(self) -> Any:
        return getattr(self.config_entry, "runtime_data", None)  # type: ignore[attr-defined]

    def _ab_lights(self) -> list[str]:
        return list(self.config_entry.options.get(CONF_ENTITIES, []))  # type: ignore[attr-defined]

    def _area_of(self, entity_id: str, config: dict[str, Any]) -> tuple[str | None, str]:
        bridge = self._ab_bridge()
        manual = (config[C_LIGHTS].get(entity_id) or {}).get(F_AREA)
        if manual:
            return manual, "manual"
        if bridge is not None:
            return bridge.light_area(entity_id)
        return None, "none"

    def _area_name(self, area_id: str | None) -> str:
        if not area_id:
            return "—"
        area = ar.async_get(self.hass).async_get_area(area_id)  # type: ignore[attr-defined]
        return area.name if area else area_id

    def _t(self, key: str, **kwargs: Any) -> str:
        return label(language(self.hass.config.language), key, **kwargs)  # type: ignore[attr-defined]

    def _light_name(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)  # type: ignore[attr-defined]
        return state.name if state else entity_id

    def _chart(
        self, curve: BrightnessCurve, minimum: float | None = None, maximum: float | None = None
    ) -> str:
        """Markdown image of a curve (rendered by the integration's view)."""
        bridge = self._ab_bridge()
        if bridge is None:
            return ""
        now = dt_util.now()
        points = quote(curve.format().replace("\n", ";"))
        url = (
            f"/api/{DOMAIN}/curve?token={bridge.qr_token}&points={points}"
            f"&now={now.hour * 60 + now.minute}"
        )
        if minimum is not None:
            url += f"&min={minimum:g}"
        if maximum is not None:
            url += f"&max={maximum:g}"
        return f"![curve]({url})"

    def _parse_curve(self, text: str, errors: dict[str, str]) -> BrightnessCurve | None:
        try:
            return BrightnessCurve.parse(text)
        except CurveError as err:
            errors[K_POINTS] = "invalid_curve"
            self._ab_curve_error = str(err)
            return None

    def _apply_curve(
        self, partial: dict[str, Any], user_input: dict[str, Any], errors: dict[str, str]
    ) -> None:
        """Own curve of a room / light (text points), or back to the inherited one."""
        if user_input.get(K_CUSTOM_CURVE):
            curve = self._parse_curve(user_input.get(K_POINTS, ""), errors)
            if curve is not None:
                partial[F_CURVE] = curve.to_config()
        else:
            partial.pop(F_CURVE, None)

    def _apply_partial(
        self, partial: dict[str, Any], user_input: dict[str, Any], level: str
    ) -> None:
        """Copy the fields of a level's form into its partial profile."""
        fields = LEVEL_UI[level]
        for key in fields["tristate"]:
            if key in user_input:
                partial[key] = _from_tristate(user_input[key])
        for key in fields["select"]:
            value = user_input.get(key)
            partial[key] = None if value in (None, "", SELECT_OPTIONS[key][1]) else value
        for key in fields["number"]:
            value = user_input.get(key)
            partial[key] = None if value in (None, "") else value
        for key in fields["time"]:
            partial[key] = hhmm(user_input.get(key))
        for key in fields.get("entity", ()):
            partial[key] = user_input.get(key) or None
        for key in list(partial):
            if partial[key] is None:
                del partial[key]

    def _partial_schema(self, partial: dict[str, Any], level: str) -> dict[Any, Any]:
        fields = LEVEL_UI[level]
        schema: dict[Any, Any] = {}
        for key in fields["select"]:
            default = partial.get(key) or SELECT_OPTIONS[key][1]
            schema[probatio.Required(key, default=default)] = select_selector(key)
        for key in fields["tristate"]:
            schema[probatio.Required(key, default=_to_tristate(partial.get(key)))] = TRISTATE
        for key in fields["number"]:
            schema[probatio.Optional(key, description={"suggested_value": partial.get(key)})] = (
                NUMBER_SELECTORS[key]
            )
        for key in fields["time"]:
            schema[probatio.Optional(key, description={"suggested_value": partial.get(key)})] = TIME
        for key in fields.get("entity", ()):
            schema[probatio.Optional(key, description={"suggested_value": partial.get(key)})] = (
                LUX_SENSOR
            )
        return schema

    # -------------------------------------------------------------- solar texts

    def _sun_text(self) -> str:
        """Sun now and today's events (or why it is not used)."""
        bridge = self._ab_bridge()
        if bridge is None:
            return ""
        conditions = bridge.brightness_conditions()
        sun = conditions.sun
        if sun is None:
            return self._t("sun_unavailable")
        events = bridge.sun.events()

        def hhmm(value: Any) -> str:
            return f"{dt_util.as_local(value):%H:%M}" if value else "—"

        return self._t(
            "sun_now",
            elevation=f"{sun.elevation:.1f}",
            phase=self._t(f"phase_{sun.phase}"),
            source=self._t(f"source_{sun.source}"),
            dawn=hhmm(events.dawn if events else None),
            sunrise=hhmm(events.sunrise if events else None),
            sunset=hhmm(events.sunset if events else None),
            dusk=hhmm(events.dusk if events else None),
        )

    def _trace(self, target: BrightnessTarget) -> str:
        """How the target was computed, step by step."""
        daylight = target.daylight
        if target.source == BASE_SOLAR and daylight is not None:
            night = (
                "—"
                if target.night_level is None
                else f"{target.night_weight:.0%} → {target.night_level:g} %"
            )
            common = {
                "daylight": f"{daylight.value:.2f}",
                "response": f"{target.solar_response:.2f}",
                "awake": f"{target.awake:.0f}",
                "night": night,
                "base": f"{target.base:.0f}",
            }
            if daylight.source == SOURCE_LUX:
                held = "_held" if daylight.held else ""
                text = self._t(
                    "trace_lux",
                    lux=f"{daylight.lux:g}",
                    placement=self._t(f"lux_{daylight.placement}{held}"),
                    **common,
                )
            else:
                elevation = f"{target.sun.elevation:.1f}" if target.sun else "—"
                text = self._t("trace_solar", elevation=elevation, **common)
        else:
            text = self._t(
                "trace_curve", source=self._t(f"src_{target.source}"), base=f"{target.base:.0f}"
            )
        text += self._t(
            "trace_rest",
            factor=f"{target.factor:g}",
            min=f"{target.minimum:g}",
            max=f"{target.maximum:g}",
            final=target.final,
        )
        if target.estimated_lumens is not None:
            text += f" ≈ {target.estimated_lumens:g} lm"
        if target.notes:
            text += f" ({', '.join(target.notes)})"
        return text

    def _day_chart(self, profile: EffectiveProfile, entity_id: str | None = None) -> str:
        """Target computed over today with the sun's elevation."""
        bridge = self._ab_bridge()
        if bridge is None:
            return ""
        hardware, white = None, True
        library = get_library(self.hass)  # type: ignore[attr-defined]
        if entity_id and library:
            hardware, white = library.limits(entity_id), library.white_mode(entity_id)
        points, sun = [], []
        for minute, local in bridge.sun.day_samples(20):
            conditions = bridge.brightness_conditions(local, forecast=True)
            final = profile.target(conditions, hardware, white).final
            points.append(f"{minute // 60:02d}:{minute % 60:02d} {final}")
            if conditions.sun is not None:
                sun.append(f"{minute}:{conditions.sun.elevation:.1f}")
        now = dt_util.now()
        url = (
            f"/api/{DOMAIN}/curve?token={bridge.qr_token}&points={quote(';'.join(points))}"
            f"&now={now.hour * 60 + now.minute}&smooth=1"
            f"&min={profile.min_brightness:g}&max={profile.max_brightness:g}"
        )
        if sun:
            url += f"&sun={quote(','.join(sun))}"
        return f"![day]({url})\n\n{self._t('chart_legend')}"

    def _safe_curve(self, text: str, fallback: BrightnessCurve) -> BrightnessCurve:
        try:
            return BrightnessCurve.parse(text)
        except CurveError:
            return fallback

    # ------------------------------------------------------------------- menu

    async def async_step_adaptive_brightness(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Adaptive Brightness menu."""
        return self.async_show_menu(  # type: ignore[attr-defined]
            step_id="adaptive_brightness",
            menu_options=[
                "ab_overview",
                "ab_global",
                "ab_curve",
                "ab_rooms",
                "ab_functions",
                "ab_lights",
            ],
        )
