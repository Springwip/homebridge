# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive Brightness screens: rooms (Home Assistant areas)."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import area_registry as ar, selector
import probatio

from .brightness_flow_base import (
    K_CUSTOM_CURVE,
    K_POINTS,
    K_PREVIEW,
    K_RESET,
    K_ROOM,
    LEVEL_ROOM_UI,
    POINTS,
    BrightnessFlowBase,
)
from .brightness_labels import suggested_minimum
from .brightness_profiles import (
    C_ROOMS,
    F_CURVE,
    F_MAX,
    F_MIN,
    overrides,
    resolve_profile,
)


class RoomSteps(BrightnessFlowBase):
    """Adaptive Brightness screens: rooms (Home Assistant areas)."""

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
            data_schema=probatio.Schema({probatio.Required(K_ROOM): selector.AreaSelector()}),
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
            self._apply_curve(partial, user_input, errors)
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
        schema[probatio.Required(K_CUSTOM_CURVE, default=F_CURVE in partial)] = bool
        schema[probatio.Optional(K_POINTS, default=points)] = POINTS
        schema[probatio.Optional(K_PREVIEW, default=False)] = bool
        schema[probatio.Optional(K_RESET, default=False)] = bool
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="ab_room",
            data_schema=probatio.Schema(schema),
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
                "target": self._trace(
                    effective.target(
                        self._ab_bridge().brightness_conditions(),
                        lux=self._ab_bridge().lux.reading(effective),
                    )
                )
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
