# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive Brightness screens: overview, global profile, hourly curve."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import selector
from homeassistant.util import dt as dt_util
import probatio

from .brightness_curve import BrightnessCurve
from .brightness_flow_base import (
    K_POINTS,
    K_PREVIEW,
    K_RESET,
    LUX_SENSOR,
    MINUTES,
    NUMBER_SELECTORS,
    PERCENT,
    POINTS,
    SECONDS,
    SHARE,
    TIME,
    BrightnessFlowBase,
    hhmm,
    number_selector,
    select_selector,
)
from .brightness_profiles import (
    AUTOMATIONS_IGNORE,
    AUTOMATIONS_SUSPEND,
    C_ENABLED,
    C_GLOBAL,
    E_AUTOMATIONS,
    E_FULL_ELEVATION,
    E_INTERVAL,
    E_MAX_STEP,
    E_SUN_SOURCE,
    E_THRESHOLD,
    ENGINE_DEFAULTS,
    F_CALIBRATION,
    F_CONTINUOUS,
    F_CURVE,
    F_DAY,
    F_DAYLIGHT_SENSITIVITY,
    F_EVENING,
    F_LUX_FULL,
    F_LUX_PLACEMENT,
    F_LUX_SENSOR,
    F_MAX,
    F_MIN,
    F_MODE,
    F_NIGHT,
    F_NIGHT_END,
    F_NIGHT_RAMP,
    F_NIGHT_START,
    F_ON_TURN_ON,
    F_REFERENCE_LUMENS,
    F_RESUME_ON_TURN_ON,
    F_SUSPEND_MINUTES,
    F_TRANSITION,
    F_TURN_ON_TRANSITION,
    PROFILE_DEFAULTS,
    SUN_SOURCES,
    overrides,
    resolve_profile,
)
from .solar import LUX_OUTDOOR
from .status import LightsSummary, summarize


class GlobalSteps(BrightnessFlowBase):
    """Adaptive Brightness screens: overview, global profile, hourly curve."""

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
            data_schema=probatio.Schema({}),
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
                    user_input[key] = hhmm(user_input.get(key)) or PROFILE_DEFAULTS[key]
                for key in (F_LUX_SENSOR, F_LUX_FULL):  # optional: cleared when left empty
                    if user_input.get(key) in (None, ""):
                        user_input.pop(key, None)
                        config[C_GLOBAL].pop(key, None)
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
            probatio.Required(C_ENABLED, default=bool(config.get(C_ENABLED))): bool,
            probatio.Required(F_MODE, default=current[F_MODE]): select_selector(
                F_MODE, with_unset=False
            ),
            probatio.Required(E_SUN_SOURCE, default=current[E_SUN_SOURCE]): sun_sources,
            probatio.Required(F_EVENING, default=current[F_EVENING]): PERCENT,
            probatio.Required(F_DAY, default=current[F_DAY]): PERCENT,
            probatio.Required(F_NIGHT, default=current[F_NIGHT]): PERCENT,
            probatio.Required(F_NIGHT_START, default=current[F_NIGHT_START]): TIME,
            probatio.Required(F_NIGHT_END, default=current[F_NIGHT_END]): TIME,
            probatio.Required(F_NIGHT_RAMP, default=current[F_NIGHT_RAMP]): (
                NUMBER_SELECTORS[F_NIGHT_RAMP]
            ),
            probatio.Required(
                F_DAYLIGHT_SENSITIVITY, default=current[F_DAYLIGHT_SENSITIVITY]
            ): SHARE,
            probatio.Required(E_FULL_ELEVATION, default=current[E_FULL_ELEVATION]): number_selector(
                5, 70, 1, "°"
            ),
            probatio.Optional(
                F_LUX_SENSOR, description={"suggested_value": current[F_LUX_SENSOR]}
            ): LUX_SENSOR,
            probatio.Required(
                F_LUX_PLACEMENT, default=current[F_LUX_PLACEMENT] or LUX_OUTDOOR
            ): select_selector(F_LUX_PLACEMENT, with_unset=False),
            probatio.Optional(
                F_LUX_FULL, description={"suggested_value": current[F_LUX_FULL]}
            ): NUMBER_SELECTORS[F_LUX_FULL],
            probatio.Required(F_ON_TURN_ON, default=current[F_ON_TURN_ON]): bool,
            probatio.Required(F_CONTINUOUS, default=current[F_CONTINUOUS]): bool,
            probatio.Required(F_MIN, default=current[F_MIN]): PERCENT,
            probatio.Required(F_MAX, default=current[F_MAX]): PERCENT,
            probatio.Required(F_TRANSITION, default=current[F_TRANSITION]): SECONDS,
            probatio.Required(F_TURN_ON_TRANSITION, default=current[F_TURN_ON_TRANSITION]): SECONDS,
            probatio.Required(E_INTERVAL, default=current[E_INTERVAL]): number_selector(
                10, 3600, 10, "s"
            ),
            probatio.Required(E_THRESHOLD, default=current[E_THRESHOLD]): number_selector(
                1, 50, 1, "%"
            ),
            probatio.Required(E_MAX_STEP, default=current[E_MAX_STEP]): number_selector(
                1, 100, 1, "%"
            ),
            probatio.Required(F_SUSPEND_MINUTES, default=current[F_SUSPEND_MINUTES]): MINUTES,
            probatio.Required(F_RESUME_ON_TURN_ON, default=current[F_RESUME_ON_TURN_ON]): bool,
            probatio.Required(F_CALIBRATION, default=current[F_CALIBRATION]): bool,
            probatio.Required(F_REFERENCE_LUMENS, default=current[F_REFERENCE_LUMENS]): (
                NUMBER_SELECTORS[F_REFERENCE_LUMENS]
            ),
            probatio.Required(E_AUTOMATIONS, default=current[E_AUTOMATIONS]): automations,
        }
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_global",
            data_schema=probatio.Schema(schema),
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
            data_schema=probatio.Schema(
                {
                    probatio.Required(K_POINTS, default=text): POINTS,
                    probatio.Optional(K_PREVIEW, default=False): bool,
                    probatio.Optional(K_RESET, default=False): bool,
                }
            ),
            errors=errors,
            description_placeholders={
                "chart": self._chart(shown),
                "error": getattr(self, "_ab_curve_error", "") if errors else "",
            },
        )
