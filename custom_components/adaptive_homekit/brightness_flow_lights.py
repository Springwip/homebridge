# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive Brightness screens: individual lights and functional profiles."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util
import probatio

from .brightness_flow_base import (
    FUNCTION_NONE,
    K_ACCEPT,
    K_CUSTOM_CURVE,
    K_FUNCTION,
    K_LIGHT,
    K_POINTS,
    K_PREVIEW,
    K_RESET,
    LEVEL_FUNCTION_UI,
    LEVEL_LIGHT_UI,
    POINTS,
    BrightnessFlowBase,
    number_selector,
)
from .brightness_profiles import (
    C_FUNCTIONS,
    C_LIGHTS,
    DEFAULT_FACTOR,
    F_AREA,
    F_CALIBRATION_FACTOR,
    F_CURVE,
    F_FACTOR,
    F_FUNCTION,
    F_MAX,
    F_MIN,
    F_NIGHT_BEHAVIOUR,
    F_SOLAR_RESPONSE,
    FUNCTION_DEFAULTS,
    FUNCTIONS,
    LEVEL_BUILTIN,
    LEVEL_FUNCTION,
    LEVEL_GLOBAL,
    PROFILE_DEFAULTS,
    function_profile,
    has_custom_settings,
    overrides,
    resolve_profile,
)
from .device_library import get_library
from .function_hints import FunctionHint, suggest_function


class LightSteps(BrightnessFlowBase):
    """Adaptive Brightness screens: individual lights and functional profiles."""

    # ------------------------------------------------------------------- lights

    def _function_hint(self, entity_id: str, area_id: str | None) -> FunctionHint | None:
        """Suggested function of a light (name, form from the library, room)."""
        library = get_library(self.hass)  # type: ignore[attr-defined]
        kind = library.hardware(entity_id).profile.get("kind") if library else None
        room = self._area_name(area_id) if area_id else None
        return suggest_function(self._light_name(entity_id), kind, room)

    def _hint_text(self, hint: FunctionHint) -> str:
        detail = hint.detail
        if hint.clue == "kind" and (kind := self._t(f"kind_{detail}")) != f"kind_{detail}":
            detail = kind
        why = self._t(f"why_{hint.clue}", detail=detail)
        return self._t("suggestion_line", function=self._t(f"fn_{hint.function}"), why=why)

    async def async_step_ab_lights(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a light to customise, or accept suggested functions."""
        config = self._ab_config()
        hints: dict[str, FunctionHint] = {}
        for entity_id in self._ab_lights():
            partial = config[C_LIGHTS].get(entity_id) or {}
            if partial.get(F_FUNCTION):
                continue  # a function chosen by the user is never second-guessed
            area_id, _source = self._area_of(entity_id, config)
            if hint := self._function_hint(entity_id, area_id):
                hints[entity_id] = hint
        errors: dict[str, str] = {}
        if user_input is not None:
            accepted = [e for e in user_input.get(K_ACCEPT) or [] if e in hints]
            if accepted:
                for entity_id in accepted:
                    partial = dict(config[C_LIGHTS].get(entity_id) or {})
                    partial[F_FUNCTION] = hints[entity_id].function
                    config[C_LIGHTS][entity_id] = partial
                return self._ab_save(config)
            if user_input.get(K_LIGHT):
                self._ab_light = user_input[K_LIGHT]
                return await self.async_step_ab_light()
            errors["base"] = "choose_light"
        lines = []
        for entity_id in self._ab_lights():
            area_id, source = self._area_of(entity_id, config)
            profile = resolve_profile(config, entity_id, area_id)
            line = self._t(
                "lights_line",
                name=self._light_name(entity_id),
                level=self._t(profile.level),
                room=self._area_name(area_id) + (self._t("manual") if source == "manual" else ""),
            )
            if profile.function:
                line += f" · {self._t('fn_' + profile.function)}"
            elif entity_id in hints:
                line += f" · {self._hint_text(hints[entity_id])}"
            lines.append(line)
        schema: dict[Any, Any] = {
            probatio.Optional(K_LIGHT): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="light", include_entities=self._ab_lights())
            )
        }
        if hints:
            schema[probatio.Optional(K_ACCEPT, default=[])] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(
                            value=entity_id,
                            label=f"{self._light_name(entity_id)} → "
                            f"{self._t('fn_' + hint.function)}",
                        )
                        for entity_id, hint in hints.items()
                    ],
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            )
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_lights",
            data_schema=probatio.Schema(schema),
            errors=errors,
            description_placeholders={"lights": "\n".join(lines) or "—"},
        )

    def _apply_light_input(
        self, partial: dict[str, Any], user_input: dict[str, Any], errors: dict[str, str]
    ) -> None:
        """Copy the light form into the light's partial settings."""
        self._apply_partial(partial, user_input, LEVEL_LIGHT_UI)
        _set_or_drop(partial, F_AREA, user_input.get(F_AREA) or None)
        function = user_input.get(F_FUNCTION, FUNCTION_NONE)
        _set_or_drop(partial, F_FUNCTION, None if function == FUNCTION_NONE else function or None)
        for key in (F_CALIBRATION_FACTOR, F_FACTOR):
            value = user_input.get(key, DEFAULT_FACTOR)
            unset = value in (None, "") or float(value) == DEFAULT_FACTOR
            _set_or_drop(partial, key, None if unset else float(value))
        self._apply_curve(partial, user_input, errors)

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
            self._apply_light_input(partial, user_input, errors)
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
        lux = bridge.lux.reading(effective) if bridge else None
        target = effective.target(conditions, hardware, white, lux)
        points = (user_input.get(K_POINTS) if user_input else None) or effective.curve.format()
        schema: dict[Any, Any] = {
            probatio.Optional(F_AREA, description={"suggested_value": partial.get(F_AREA)}): (
                selector.AreaSelector()
            ),
            probatio.Required(F_FUNCTION, default=partial.get(F_FUNCTION, FUNCTION_NONE)): (
                self._function_selector(with_none=True)
            ),
            probatio.Required(
                F_FACTOR, default=partial.get(F_FACTOR, DEFAULT_FACTOR)
            ): number_selector(0.05, 4, 0.05, "×"),
            probatio.Required(
                F_CALIBRATION_FACTOR, default=partial.get(F_CALIBRATION_FACTOR, DEFAULT_FACTOR)
            ): number_selector(0.1, 4, 0.05, "×"),
        }
        schema.update(self._partial_schema(partial, LEVEL_LIGHT_UI))
        schema[probatio.Required(K_CUSTOM_CURVE, default=F_CURVE in partial)] = bool
        schema[probatio.Optional(K_POINTS, default=points)] = POINTS
        schema[probatio.Optional(K_PREVIEW, default=False)] = bool
        schema[probatio.Optional(K_RESET, default=False)] = bool
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_light",
            data_schema=probatio.Schema(schema),
            errors=errors,
            description_placeholders={
                "light": self._light_name(entity_id),
                "level": self._t(effective.level),
                "room": self._area_name(area_id)
                + (self._t("manual") if source == "manual" else ""),
                "custom": self._t("yes" if has_custom_settings(partial, light=True) else "no"),
                "curve_source": self._t(effective.sources[F_CURVE]),
                "function": self._t(f"fn_{effective.function or 'none'}"),
                "suggestion": (
                    self._hint_text(hint)
                    if not effective.function and (hint := self._function_hint(entity_id, area_id))
                    else ""
                ),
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
            data_schema=probatio.Schema({probatio.Required(K_FUNCTION): self._function_selector()}),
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
            probatio.Required(F_FACTOR, default=factor): number_selector(0.05, 4, 0.05, "×"),
        }
        schema.update(self._partial_schema(partial, LEVEL_FUNCTION_UI))
        schema[probatio.Optional(K_RESET, default=False)] = bool
        shown = {**PROFILE_DEFAULTS, **builtin}
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_function",
            data_schema=probatio.Schema(schema),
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


def _set_or_drop(partial: dict[str, Any], key: str, value: Any) -> None:
    """Store a value, or remove the key so that it is inherited again."""
    if value is None:
        partial.pop(key, None)
    else:
        partial[key] = value
