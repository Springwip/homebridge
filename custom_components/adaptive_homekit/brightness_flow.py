"""Adaptive Brightness section of the options flow.

Lives in the integration's existing configuration UI (Settings → Devices &
services → Adaptive HomeKit Bridge → Configure → Adaptive Brightness), so there
is no second configuration system. Curves are edited as text points and shown
as an SVG chart rendered by :class:`CurveView`; a curve can be previewed before
it is saved.
"""

from __future__ import annotations

import copy
from typing import Any
from urllib.parse import quote

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import area_registry as ar, selector
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .brightness_curve import BrightnessCurve, CurveError
from .brightness_labels import label, language, suggested_minimum
from .brightness_profiles import (
    AUTOMATIONS_IGNORE,
    AUTOMATIONS_SUSPEND,
    BASE_SOLAR,
    C_ENABLED,
    C_FUNCTIONS,
    C_GLOBAL,
    C_LIGHTS,
    C_ROOMS,
    DEFAULT_FACTOR,
    E_AUTOMATIONS,
    E_FULL_ELEVATION,
    E_INTERVAL,
    E_MAX_STEP,
    E_SUN_SOURCE,
    E_THRESHOLD,
    ENGINE_DEFAULTS,
    F_AREA,
    F_CALIBRATION,
    F_CALIBRATION_FACTOR,
    F_CONTINUOUS,
    F_CURVE,
    F_DAY,
    F_DAYLIGHT_SENSITIVITY,
    F_ENABLED,
    F_EVENING,
    F_EXPOSURE,
    F_FACTOR,
    F_FUNCTION,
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
    F_RESUME_ON_TURN_ON,
    F_SOLAR_RESPONSE,
    F_SUSPEND_MINUTES,
    F_TRANSITION,
    F_TURN_ON_TRANSITION,
    F_WINDOWS,
    FUNCTION_DEFAULTS,
    FUNCTIONS,
    LEVEL_BUILTIN,
    LEVEL_FUNCTION,
    LEVEL_GLOBAL,
    MODES,
    NIGHT_BEHAVIOURS,
    PROFILE_DEFAULTS,
    SUN_SOURCES,
    BrightnessTarget,
    EffectiveProfile,
    default_config,
    function_profile,
    has_custom_settings,
    overrides,
    resolve_profile,
)
from .const import CONF_ADAPTIVE_BRIGHTNESS, CONF_ENTITIES, DOMAIN
from .device_library import get_library
from .solar import EXPOSURES, ORIENTATIONS
from .status import LightsSummary, summarize

K_POINTS = "points"
K_PREVIEW = "preview"
K_RESET = "reset"
K_CUSTOM_CURVE = "custom_curve"
K_ROOM = "room"
K_LIGHT = "light"
INHERIT, ON, OFF = "inherit", "on", "off"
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
        "select": (F_MODE, F_ORIENTATION, F_EXPOSURE),
        "number": (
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
}


def _number(minimum: float, maximum: float, step: float, unit: str) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            unit_of_measurement=unit,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


PERCENT = _number(1, 100, 1, "%")
SHARE = _number(0, 100, 5, "%")
SECONDS = _number(0, 3600, 0.5, "s")
MINUTES = _number(0, 1440, 1, "min")
NUMBER_SELECTORS = {
    F_MIN: PERCENT,
    F_MAX: PERCENT,
    F_TRANSITION: SECONDS,
    F_TURN_ON_TRANSITION: SECONDS,
    F_SUSPEND_MINUTES: MINUTES,
    F_REFERENCE_LUMENS: _number(10, 20000, 10, "lm"),
    F_EVENING: PERCENT,
    F_DAY: PERCENT,
    F_NIGHT: PERCENT,
    F_NIGHT_RAMP: _number(0, 360, 5, "min"),
    F_DAYLIGHT_SENSITIVITY: SHARE,
    F_SOLAR_RESPONSE: SHARE,
}


def _select(field: str, with_unset: bool = True) -> selector.SelectSelector:
    options, unset = SELECT_OPTIONS[field]
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=([unset] if with_unset else []) + list(options), translation_key=field
        )
    )


def _hhmm(value: Any) -> str | None:
    """'22:30:00' (time selector) → '22:30'."""
    if value in (None, ""):
        return None
    parts = str(value).split(":")
    return f"{int(parts[0]):02d}:{int(parts[1]):02d}" if len(parts) >= 2 else None


def _to_tristate(value: Any) -> str:
    return INHERIT if value is None else (ON if value else OFF)


def _from_tristate(value: str) -> bool | None:
    return None if value in (None, INHERIT) else value == ON


class BrightnessOptionsMixin:
    """Steps of the Adaptive Brightness section (mixed into the OptionsFlow)."""

    _ab_room: str | None = None
    _ab_light: str | None = None
    _ab_function: str = "main"

    # ----------------------------------------------------------------- helpers

    def _ab_config(self) -> dict[str, Any]:
        stored = self.config_entry.options.get(CONF_ADAPTIVE_BRIGHTNESS)  # type: ignore[attr-defined]
        config = copy.deepcopy(stored) if stored else default_config()
        for key in (C_GLOBAL, C_ROOMS, C_FUNCTIONS, C_LIGHTS):
            config.setdefault(key, {})
        return config

    def _ab_save(self, config: dict[str, Any]) -> ConfigFlowResult:
        options = dict(self.config_entry.options)  # type: ignore[attr-defined]
        options[CONF_ADAPTIVE_BRIGHTNESS] = config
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
            partial[key] = _hhmm(user_input.get(key))
        for key in list(partial):
            if partial[key] is None:
                del partial[key]

    def _partial_schema(self, partial: dict[str, Any], level: str) -> dict[Any, Any]:
        fields = LEVEL_UI[level]
        schema: dict[Any, Any] = {}
        for key in fields["select"]:
            default = partial.get(key) or SELECT_OPTIONS[key][1]
            schema[vol.Required(key, default=default)] = _select(key)
        for key in fields["tristate"]:
            schema[vol.Required(key, default=_to_tristate(partial.get(key)))] = TRISTATE
        for key in fields["number"]:
            schema[vol.Optional(key, description={"suggested_value": partial.get(key)})] = (
                NUMBER_SELECTORS[key]
            )
        for key in fields["time"]:
            schema[vol.Optional(key, description={"suggested_value": partial.get(key)})] = TIME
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
        if target.source == BASE_SOLAR and target.sun is not None:
            night = (
                "—"
                if target.night_level is None
                else f"{target.night_weight:.0%} → {target.night_level:g} %"
            )
            text = self._t(
                "trace_solar",
                elevation=f"{target.sun.elevation:.1f}",
                daylight=f"{target.daylight.value if target.daylight else 0:.2f}",
                response=f"{target.solar_response:.2f}",
                awake=f"{target.awake:.0f}",
                night=night,
                base=f"{target.base:.0f}",
            )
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

    # ---------------------------------------------------------------- overview

    async def async_step_ab_overview(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Status of the engine and of every light."""
        if user_input is not None:
            return await self.async_step_adaptive_brightness()
        config = self._ab_config()
        bridge = self._ab_bridge()
        lines = []
        for entity_id in self._ab_lights():
            accessory = bridge.accessories.get(entity_id) if bridge else None
            controller = accessory.brightness if accessory else None
            if controller is None:
                lines.append(f"- **{self._light_name(entity_id)}** — {self._t('no_brightness')}")
                continue
            status = controller.status()
            if status["suspended"]:
                until = dt_util.parse_datetime(status["suspended_until"] or "")
                state = self._t(
                    "suspended",
                    time=f"{dt_util.as_local(until):%H:%M}" if until else "—",
                    source=self._t(f"source_{controller.suspend_source}"),
                )
            elif status["controlling"]:
                state = self._t("automatic")
            else:
                state = self._t("off_state")
            current = (
                self._t("light_off") if status["current"] is None else f"{status['current']} %"
            )
            lines.append(
                self._t(
                    "light_line",
                    name=self._light_name(entity_id),
                    current=current,
                    target=status["target"],
                    room=self._area_name(status["area_id"]),
                    level=self._t(status["level"]),
                    state=state,
                )
            )
        global_profile = resolve_profile(config, "", None)
        summary = summarize(bridge) if bridge else LightsSummary([], [], [], [], [], [])
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_overview",
            data_schema=vol.Schema({}),
            description_placeholders={
                "status": self._t("enabled" if config.get(C_ENABLED) else "disabled"),
                "engine": self._t(
                    "running" if bridge and bridge.running and config.get(C_ENABLED) else "stopped"
                ),
                "compatible": str(len(summary.ab_compatible)),
                "controlled": str(len(summary.ab_controlled)),
                "suspended": str(len(summary.ab_suspended)),
                "sun": self._sun_text(),
                "chart": self._day_chart(global_profile),
                "lights": "\n".join(lines) or "—",
            },
        )

    # ------------------------------------------------------------------ global

    async def async_step_ab_global(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Global profile and engine settings."""
        config = self._ab_config()
        current = {
            **PROFILE_DEFAULTS,
            **ENGINE_DEFAULTS,
            **overrides(config[C_GLOBAL]),
            **{k: v for k, v in config[C_GLOBAL].items() if k in ENGINE_DEFAULTS},
        }
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[F_MIN] > user_input[F_MAX]:
                errors["base"] = "invalid_range"
            else:
                config[C_ENABLED] = user_input.pop(C_ENABLED)
                for key in (F_NIGHT_START, F_NIGHT_END):
                    user_input[key] = _hhmm(user_input.get(key)) or PROFILE_DEFAULTS[key]
                config[C_GLOBAL].update(user_input)
                return self._ab_save(config)
        automations = selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[AUTOMATIONS_SUSPEND, AUTOMATIONS_IGNORE], translation_key="automations"
            )
        )
        sun_sources = selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(SUN_SOURCES), translation_key="sun_source")
        )
        schema = {
            vol.Required(C_ENABLED, default=bool(config.get(C_ENABLED))): bool,
            vol.Required(F_MODE, default=current[F_MODE]): _select(F_MODE, with_unset=False),
            vol.Required(E_SUN_SOURCE, default=current[E_SUN_SOURCE]): sun_sources,
            vol.Required(F_EVENING, default=current[F_EVENING]): PERCENT,
            vol.Required(F_DAY, default=current[F_DAY]): PERCENT,
            vol.Required(F_NIGHT, default=current[F_NIGHT]): PERCENT,
            vol.Required(F_NIGHT_START, default=current[F_NIGHT_START]): TIME,
            vol.Required(F_NIGHT_END, default=current[F_NIGHT_END]): TIME,
            vol.Required(F_NIGHT_RAMP, default=current[F_NIGHT_RAMP]): (
                NUMBER_SELECTORS[F_NIGHT_RAMP]
            ),
            vol.Required(F_DAYLIGHT_SENSITIVITY, default=current[F_DAYLIGHT_SENSITIVITY]): SHARE,
            vol.Required(E_FULL_ELEVATION, default=current[E_FULL_ELEVATION]): _number(
                5, 70, 1, "°"
            ),
            vol.Required(F_ON_TURN_ON, default=current[F_ON_TURN_ON]): bool,
            vol.Required(F_CONTINUOUS, default=current[F_CONTINUOUS]): bool,
            vol.Required(F_MIN, default=current[F_MIN]): PERCENT,
            vol.Required(F_MAX, default=current[F_MAX]): PERCENT,
            vol.Required(F_TRANSITION, default=current[F_TRANSITION]): SECONDS,
            vol.Required(F_TURN_ON_TRANSITION, default=current[F_TURN_ON_TRANSITION]): SECONDS,
            vol.Required(E_INTERVAL, default=current[E_INTERVAL]): _number(10, 3600, 10, "s"),
            vol.Required(E_THRESHOLD, default=current[E_THRESHOLD]): _number(1, 50, 1, "%"),
            vol.Required(E_MAX_STEP, default=current[E_MAX_STEP]): _number(1, 100, 1, "%"),
            vol.Required(F_SUSPEND_MINUTES, default=current[F_SUSPEND_MINUTES]): MINUTES,
            vol.Required(F_RESUME_ON_TURN_ON, default=current[F_RESUME_ON_TURN_ON]): bool,
            vol.Required(F_CALIBRATION, default=current[F_CALIBRATION]): bool,
            vol.Required(F_REFERENCE_LUMENS, default=current[F_REFERENCE_LUMENS]): (
                NUMBER_SELECTORS[F_REFERENCE_LUMENS]
            ),
            vol.Required(E_AUTOMATIONS, default=current[E_AUTOMATIONS]): automations,
        }
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_global",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={"sun": self._sun_text()},
        )

    # ------------------------------------------------------------ global curve

    async def async_step_ab_curve(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the global curve (with preview)."""
        config = self._ab_config()
        stored = BrightnessCurve.from_config(config[C_GLOBAL].get(F_CURVE))
        errors: dict[str, str] = {}
        text = stored.format()
        if user_input is not None:
            if user_input.get(K_RESET):
                config[C_GLOBAL].pop(F_CURVE, None)
                return self._ab_save(config)
            text = user_input.get(K_POINTS, "")
            curve = self._parse_curve(text, errors)
            if curve is not None and not user_input.get(K_PREVIEW):
                config[C_GLOBAL][F_CURVE] = curve.to_config()
                return self._ab_save(config)
        shown = self._safe_curve(text, stored)
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_curve",
            data_schema=vol.Schema(
                {
                    vol.Required(K_POINTS, default=text): POINTS,
                    vol.Optional(K_PREVIEW, default=False): bool,
                    vol.Optional(K_RESET, default=False): bool,
                }
            ),
            errors=errors,
            description_placeholders={
                "chart": self._chart(shown),
                "error": getattr(self, "_ab_curve_error", "") if errors else "",
            },
        )

    def _safe_curve(self, text: str, fallback: BrightnessCurve) -> BrightnessCurve:
        try:
            return BrightnessCurve.parse(text)
        except CurveError:
            return fallback

    # -------------------------------------------------------------------- rooms

    async def async_step_ab_rooms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Rooms (Home Assistant areas) and their lights."""
        if user_input is not None:
            self._ab_room = user_input[K_ROOM]
            return await self.async_step_ab_room()
        config = self._ab_config()
        by_area: dict[str | None, list[str]] = {}
        for entity_id in self._ab_lights():
            area_id, _source = self._area_of(entity_id, config)
            by_area.setdefault(area_id, []).append(self._light_name(entity_id))
        lines = []
        areas = sorted(
            ar.async_get(self.hass).async_list_areas(),  # type: ignore[attr-defined]
            key=lambda area: area.name.lower(),
        )
        for area in areas:
            custom = bool(overrides(config[C_ROOMS].get(area.id)))
            effective = resolve_profile(config, "", area.id)
            lines.append(
                self._t(
                    "room_line",
                    name=area.name,
                    profile=self._t("room_profile_custom" if custom else "room_profile_global"),
                    min=f"{effective.min_brightness:g}",
                    max=f"{effective.max_brightness:g}",
                    lights=", ".join(by_area.get(area.id, [])) or self._t("no_light"),
                )
            )
            if custom:
                lines.append(f"\n{self._day_chart(effective)}\n")
        if by_area.get(None):
            lines.append(self._t("no_room", lights=", ".join(by_area[None])))
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_rooms",
            data_schema=vol.Schema({vol.Required(K_ROOM): selector.AreaSelector()}),
            description_placeholders={"rooms": "\n".join(lines) or "—"},
        )

    async def async_step_ab_room(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Profile of one room."""
        assert self._ab_room is not None
        config = self._ab_config()
        partial = dict(config[C_ROOMS].get(self._ab_room) or {})
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(K_RESET):
                config[C_ROOMS].pop(self._ab_room, None)
                return self._ab_save(config)
            self._apply_partial(partial, user_input, LEVEL_ROOM_UI)
            if user_input.get(K_CUSTOM_CURVE):
                curve = self._parse_curve(user_input.get(K_POINTS, ""), errors)
                if curve is not None:
                    partial[F_CURVE] = curve.to_config()
            else:
                partial.pop(F_CURVE, None)
            if partial.get(F_MIN, 0) > partial.get(F_MAX, 100):
                errors["base"] = "invalid_range"
            if not errors and not user_input.get(K_PREVIEW):
                if partial:
                    config[C_ROOMS][self._ab_room] = partial
                else:
                    config[C_ROOMS].pop(self._ab_room, None)
                return self._ab_save(config)
            config[C_ROOMS][self._ab_room] = partial  # preview only
        effective = resolve_profile(config, "", self._ab_room)
        points = (user_input.get(K_POINTS) if user_input else None) or effective.curve.format()
        schema = self._partial_schema(partial, LEVEL_ROOM_UI)
        schema[vol.Required(K_CUSTOM_CURVE, default=F_CURVE in partial)] = bool
        schema[vol.Optional(K_POINTS, default=points)] = POINTS
        schema[vol.Optional(K_PREVIEW, default=False)] = bool
        schema[vol.Optional(K_RESET, default=False)] = bool
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_room",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "room": self._area_name(self._ab_room),
                "curve_source": self._t(effective.sources[F_CURVE]),
                "suggestion": (
                    self._t("suggestion", value=value)
                    if (value := suggested_minimum(self._area_name(self._ab_room)))
                    else ""
                ),
                "sun": self._sun_text(),
                "target": self._trace(effective.target(self._ab_bridge().brightness_conditions()))
                if self._ab_bridge()
                else "—",
                "chart": self._day_chart(effective),
                "curve_chart": self._chart(
                    self._safe_curve(points, effective.curve),
                    effective.min_brightness,
                    effective.max_brightness,
                ),
                "error": getattr(self, "_ab_curve_error", "") if errors else "",
            },
        )

    # ------------------------------------------------------------------- lights

    async def async_step_ab_lights(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a light to customise."""
        if user_input is not None:
            self._ab_light = user_input[K_LIGHT]
            return await self.async_step_ab_light()
        config = self._ab_config()
        lines = []
        for entity_id in self._ab_lights():
            area_id, source = self._area_of(entity_id, config)
            profile = resolve_profile(config, entity_id, area_id)
            lines.append(
                self._t(
                    "lights_line",
                    name=self._light_name(entity_id),
                    level=self._t(profile.level),
                    room=self._area_name(area_id)
                    + (self._t("manual") if source == "manual" else ""),
                )
            )
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_lights",
            data_schema=vol.Schema(
                {
                    vol.Required(K_LIGHT): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="light", include_entities=self._ab_lights()
                        )
                    )
                }
            ),
            description_placeholders={"lights": "\n".join(lines) or "—"},
        )

    async def async_step_ab_light(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Individual settings of one light."""
        assert self._ab_light is not None
        entity_id = self._ab_light
        config = self._ab_config()
        partial = dict(config[C_LIGHTS].get(entity_id) or {})
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(K_RESET):
                config[C_LIGHTS].pop(entity_id, None)
                return self._ab_save(config)
            self._apply_partial(partial, user_input, LEVEL_LIGHT_UI)
            area = user_input.get(F_AREA)
            if area:
                partial[F_AREA] = area
            else:
                partial.pop(F_AREA, None)
            function = user_input.get(F_FUNCTION, FUNCTION_NONE)
            if function and function != FUNCTION_NONE:
                partial[F_FUNCTION] = function
            else:
                partial.pop(F_FUNCTION, None)
            calibration = user_input.get(F_CALIBRATION_FACTOR, DEFAULT_FACTOR)
            if calibration in (None, "") or float(calibration) == DEFAULT_FACTOR:
                partial.pop(F_CALIBRATION_FACTOR, None)
            else:
                partial[F_CALIBRATION_FACTOR] = float(calibration)
            factor = user_input.get(F_FACTOR, DEFAULT_FACTOR)
            if factor in (None, "") or float(factor) == DEFAULT_FACTOR:
                partial.pop(F_FACTOR, None)
            else:
                partial[F_FACTOR] = float(factor)
            if user_input.get(K_CUSTOM_CURVE):
                curve = self._parse_curve(user_input.get(K_POINTS, ""), errors)
                if curve is not None:
                    partial[F_CURVE] = curve.to_config()
            else:
                partial.pop(F_CURVE, None)
            if partial.get(F_MIN, 0) > partial.get(F_MAX, 100):
                errors["base"] = "invalid_range"
            if not errors and not user_input.get(K_PREVIEW):
                if partial:
                    config[C_LIGHTS][entity_id] = partial
                else:
                    config[C_LIGHTS].pop(entity_id, None)
                return self._ab_save(config)
            config[C_LIGHTS][entity_id] = partial  # preview only
        area_id, source = self._area_of(entity_id, config)
        effective = resolve_profile(config, entity_id, area_id)
        library = get_library(self.hass)  # type: ignore[attr-defined]
        hardware = library.limits(entity_id) if library else None
        white = library.white_mode(entity_id) if library else True
        bridge = self._ab_bridge()
        conditions = bridge.brightness_conditions() if bridge else dt_util.now()
        target = effective.target(conditions, hardware, white)
        points = (user_input.get(K_POINTS) if user_input else None) or effective.curve.format()
        schema: dict[Any, Any] = {
            vol.Optional(F_AREA, description={"suggested_value": partial.get(F_AREA)}): (
                selector.AreaSelector()
            ),
            vol.Required(F_FUNCTION, default=partial.get(F_FUNCTION, FUNCTION_NONE)): (
                self._function_selector(with_none=True)
            ),
            vol.Required(F_FACTOR, default=partial.get(F_FACTOR, DEFAULT_FACTOR)): _number(
                0.05, 4, 0.05, "×"
            ),
            vol.Required(
                F_CALIBRATION_FACTOR, default=partial.get(F_CALIBRATION_FACTOR, DEFAULT_FACTOR)
            ): _number(0.1, 4, 0.05, "×"),
        }
        schema.update(self._partial_schema(partial, LEVEL_LIGHT_UI))
        schema[vol.Required(K_CUSTOM_CURVE, default=F_CURVE in partial)] = bool
        schema[vol.Optional(K_POINTS, default=points)] = POINTS
        schema[vol.Optional(K_PREVIEW, default=False)] = bool
        schema[vol.Optional(K_RESET, default=False)] = bool
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_light",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "light": self._light_name(entity_id),
                "level": self._t(effective.level),
                "room": self._area_name(area_id)
                + (self._t("manual") if source == "manual" else ""),
                "custom": self._t("yes" if has_custom_settings(partial, light=True) else "no"),
                "curve_source": self._t(effective.sources[F_CURVE]),
                "function": self._t(f"fn_{effective.function or 'none'}"),
                "sun": self._sun_text(),
                "target": self._trace(target),
                "chart": self._day_chart(effective, entity_id),
                "curve_chart": self._chart(
                    self._safe_curve(points, effective.curve),
                    effective.min_brightness,
                    effective.max_brightness,
                ),
                "error": getattr(self, "_ab_curve_error", "") if errors else "",
                "global": LEVEL_GLOBAL,
            },
        )

    # ---------------------------------------------------------------- functions

    def _function_selector(self, with_none: bool = False) -> selector.SelectSelector:
        options = ([FUNCTION_NONE] if with_none else []) + list(FUNCTIONS)
        return selector.SelectSelector(
            selector.SelectSelectorConfig(options=options, translation_key="function")
        )

    async def async_step_ab_functions(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Functional profiles (ceiling light, reading lamp, LED strip…)."""
        if user_input is not None:
            self._ab_function = user_input[K_FUNCTION]
            return await self.async_step_ab_function()
        config = self._ab_config()
        lines = []
        for function in FUNCTIONS:
            names = [
                self._light_name(entity_id)
                for entity_id in self._ab_lights()
                if (config[C_LIGHTS].get(entity_id) or {}).get(F_FUNCTION) == function
            ]
            custom = bool(overrides(config[C_FUNCTIONS].get(function)))
            values = {**PROFILE_DEFAULTS, **function_profile(config, function)}
            lines.append(
                self._t(
                    "function_line",
                    name=self._t(f"fn_{function}"),
                    profile=self._t(LEVEL_FUNCTION if custom else LEVEL_BUILTIN),
                    factor=f"{values[F_FACTOR]:g}",
                    min=f"{values[F_MIN]:g}",
                    max=f"{values[F_MAX]:g}",
                    solar=f"{values[F_SOLAR_RESPONSE]:g}",
                    night=self._t(f"night_{values[F_NIGHT_BEHAVIOUR]}"),
                    lights=", ".join(names) or self._t("no_light"),
                )
            )
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_functions",
            data_schema=vol.Schema({vol.Required(K_FUNCTION): self._function_selector()}),
            description_placeholders={"functions": "\n".join(lines)},
        )

    async def async_step_ab_function(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Profile of one function (factor, limits, transitions…)."""
        function = self._ab_function
        config = self._ab_config()
        partial = dict(config[C_FUNCTIONS].get(function) or {})
        builtin = FUNCTION_DEFAULTS.get(function, {})
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get(K_RESET):
                config[C_FUNCTIONS].pop(function, None)
                return self._ab_save(config)
            self._apply_partial(partial, user_input, LEVEL_FUNCTION_UI)
            factor = user_input.get(F_FACTOR)
            if factor in (None, "") or float(factor) == builtin.get(F_FACTOR, DEFAULT_FACTOR):
                partial.pop(F_FACTOR, None)
            else:
                partial[F_FACTOR] = float(factor)
            values = {**builtin, **partial}
            if values.get(F_MIN, 0) > values.get(F_MAX, 100):
                errors["base"] = "invalid_range"
            else:
                if partial:
                    config[C_FUNCTIONS][function] = partial
                else:
                    config[C_FUNCTIONS].pop(function, None)
                return self._ab_save(config)
        factor = partial.get(F_FACTOR, builtin.get(F_FACTOR, DEFAULT_FACTOR))
        schema: dict[Any, Any] = {
            vol.Required(F_FACTOR, default=factor): _number(0.05, 4, 0.05, "×"),
        }
        schema.update(self._partial_schema(partial, LEVEL_FUNCTION_UI))
        schema[vol.Optional(K_RESET, default=False)] = bool
        shown = {**PROFILE_DEFAULTS, **builtin}
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_function",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders={
                "function": self._t(f"fn_{function}"),
                "builtin": self._t(
                    "function_line",
                    name=self._t(LEVEL_BUILTIN),
                    profile=self._t(LEVEL_BUILTIN),
                    factor=f"{shown[F_FACTOR]:g}",
                    min=f"{shown[F_MIN]:g}",
                    max=f"{shown[F_MAX]:g}",
                    solar=f"{shown[F_SOLAR_RESPONSE]:g}",
                    night=self._t(f"night_{shown[F_NIGHT_BEHAVIOUR]}"),
                    lights="—",
                ),
            },
        )
