# SPDX-License-Identifier: GPL-3.0-or-later
"""Device Intelligence section of the options flow (hardware validation UI).

Shows what is known about each light — identity, characteristics, source and
confidence of every value, conflicts, candidate models — and lets the user
choose the model (never chosen arbitrarily when ambiguous), validate, correct
a value, mark a value as unknown, or trigger a new search.

Hardware decisions are stored in the device library, never in the
brightness preferences.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers import selector
import probatio

from .brightness_labels import label, language
from .catalog import MANUFACTURERS, MatchStatus
from .const import CONF_ENTITIES
from .device_library import LIBRARY_URL, DeviceLibrary, HardwareInfo, get_library
from .hardware import EDITABLE_FIELDS, UNKNOWN_MARK, Confidence

K_DEVICE = "device"
K_MODEL = "model"
K_VALIDATED = "validated"
K_UNKNOWN = "mark_unknown"
K_CLEAR = "clear_corrections"
K_SEARCH = "search_again"
K_ONLINE = "online"
K_REFRESH = "refresh_now"
MODEL_AUTO = "__auto__"
MODEL_NONE = "__none__"

KINDS = (
    "bulb",
    "spot",
    "candle",
    "filament",
    "strip",
    "rope",
    "lamp",
    "light_bar",
    "panel",
    "downlight",
    "other",
)
LED_TYPES = ("white", "white_ambiance", "rgb", "rgbw", "rgbww", "rgbic", "rgbwic", "rgbww_gradient")
NUMERIC_FIELDS = {
    "lumens": (1, 20000, 1, "lm"),
    "watts": (0.1, 500, 0.1, "W"),
    "ct_min_k": (1000, 10000, 10, "K"),
    "ct_max_k": (1000, 20000, 10, "K"),
    "min_brightness_pct": (0.1, 50, 0.1, "%"),
    "length_m": (0.1, 100, 0.1, "m"),
}
DISPLAY_FIELDS = (
    "manufacturer",
    "name",
    "model",
    "model_id",
    "model_numbers",
    "hw_version",
    "sw_version",
    "integration",
    "technology",
    "kind",
    "led_type",
    "base",
    "length_m",
    "lumens",
    "watts",
    "efficacy",
    "ct_min_k",
    "ct_max_k",
    "min_brightness_pct",
    "dimmable",
    "color_modes",
    "supports_transition",
    "effects",
)
STATUS_ICON = {
    MatchStatus.EXACT: "✅",
    MatchStatus.PROBABLE: "🟡",
    MatchStatus.AMBIGUOUS: "❓",
    MatchStatus.UNKNOWN: "⚠️",
}


def _format(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(v) for v in value[:8]) + (" …" if len(value) > 8 else "")
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _source(source: str) -> str:
    if source.startswith("http"):
        host = source.split("/")[2]
        return f"[{host}]({source})"
    return source


class DeviceOptionsMixin:
    """Steps of the Device Intelligence section (mixed into the OptionsFlow)."""

    _device: str | None = None

    def _library(self) -> DeviceLibrary:
        library = get_library(self.hass)  # type: ignore[attr-defined]
        assert library is not None
        return library

    def _dt(self, key: str, **kwargs: Any) -> str:
        return label(language(self.hass.config.language), key, **kwargs)  # type: ignore[attr-defined]

    def _done(self) -> ConfigFlowResult:
        # Hardware decisions live in the library: the options are unchanged.
        return self.async_create_entry(data=dict(self.config_entry.options))  # type: ignore[attr-defined]

    def _exposed(self) -> list[str]:
        return list(self.config_entry.options.get(CONF_ENTITIES, []))  # type: ignore[attr-defined]

    def _name(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)  # type: ignore[attr-defined]
        return state.name if state else entity_id

    # ------------------------------------------------------------------ menu

    async def async_step_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Device Intelligence menu."""
        return self.async_show_menu(  # type: ignore[attr-defined]
            step_id="devices", menu_options=["device_list", "device_settings"]
        )

    async def async_step_device_list(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Every exposed light with its identification status."""
        if user_input is not None:
            self._device = user_input[K_DEVICE]
            return await self.async_step_device()
        library = self._library()
        lines = []
        for entity_id in self._exposed():
            info = library.hardware(entity_id)
            lines.append(self._summary_line(entity_id, info))
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="device_list",
            data_schema=probatio.Schema(
                {
                    probatio.Required(K_DEVICE): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="light", include_entities=self._exposed()
                        )
                    )
                }
            ),
            description_placeholders={"devices": "\n".join(lines) or "—"},
        )

    def _summary_line(self, entity_id: str, info: HardwareInfo) -> str:
        status = info.match.status
        if info.model_source == "user":
            what = info.model.name if info.model else self._dt("hw_not_in_library")
            state = f"✏️ {what}"
        elif info.model is not None and info.model_source == "group":
            count = len(info.group_members)
            state = f"{STATUS_ICON[status]} {count} × {info.model.name}"
        elif info.model is not None:
            state = f"{STATUS_ICON[status]} {info.model.name}"
        elif info.group_members:
            count = len(info.group_members)
            unknown = sum(1 for key in info.group_models.values() if key is None)
            state = "⚠️ " + (
                self._dt("hw_group_unknown", count=count, unknown=unknown)
                if unknown
                else self._dt("hw_group_mixed", count=count)
            )
        elif status is MatchStatus.AMBIGUOUS:
            state = f"❓ {self._dt('hw_ambiguous', count=len(info.match.candidates))}"
        else:
            state = f"⚠️ {self._dt('hw_unknown')}"
        lumens = info.profile.lumens
        flux = (
            f"{lumens:g} lm ({self._dt('conf_' + info.profile.confidence('lumens').value)})"
            if lumens
            else self._dt("hw_no_lumens")
        )
        if lumens and info.model_source == "group":
            flux += f" {self._dt('hw_per_bulb')}"
        maker = info.identity.manufacturer or "?"
        model = info.identity.model_id or info.identity.model or "?"
        if info.group_members:
            maker = self._dt("hw_group", count=len(info.group_members)) + (
                f" · {maker}" if info.model_source == "group" else ""
            )
            model = model if info.model_source == "group" else "…"
        check = " · ✔︎" if info.validated else ""
        return f"- **{self._name(entity_id)}** — {maker} / {model} → {state} · {flux}{check}"

    # ---------------------------------------------------------------- detail

    def _details(self, info: HardwareInfo) -> str:
        lines = []
        for name in DISPLAY_FIELDS:
            item = info.profile.values.get(name)
            if item is None:
                continue
            conf = self._dt("conf_" + item.confidence.value)
            value = "—" if item.value is None else _format(item.value)
            lines.append(
                f"- {self._dt('field_' + name)}: **{value}** · {conf} · {_source(item.source)}"
            )
        for conflict in info.profile.conflicts:
            lines.append(
                "- ⚠️ "
                + self._dt(
                    "hw_conflict",
                    field=self._dt("field_" + conflict.field),
                    used=_format(conflict.used.value),
                    used_source=_source(conflict.used.source),
                    other=_format(conflict.other.value),
                    other_source=_source(conflict.other.source),
                )
            )
        if info.model is not None and (notes := info.model.data.get("notes")):
            lines.append(f"- ℹ️ {notes}")
        return "\n".join(lines)

    def _model_options(self, info: HardwareInfo) -> list[selector.SelectOptionDict]:
        library = self._library()
        options = [
            selector.SelectOptionDict(value=MODEL_AUTO, label=self._dt("hw_model_auto")),
            selector.SelectOptionDict(value=MODEL_NONE, label=self._dt("hw_not_in_library")),
        ]
        seen: set[str] = set()
        for candidate in info.match.candidates:
            model = library.catalog.models.get(candidate.key)
            if model and model.key not in seen:
                seen.add(model.key)
                options.append(
                    selector.SelectOptionDict(
                        value=model.key, label=f"★ {model.name} ({candidate.reason})"
                    )
                )
        maker = info.identity.manufacturer_key
        for model in library.catalog.for_manufacturer(maker) or library.catalog.for_manufacturer(
            None
        ):
            if model.key not in seen:
                seen.add(model.key)
                brand = MANUFACTURERS.get(model.manufacturer_key, (model.manufacturer,))[0]
                options.append(
                    selector.SelectOptionDict(value=model.key, label=f"{brand} — {model.name}")
                )
        return options

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Characteristics of one light, with corrections."""
        assert self._device is not None
        entity_id = self._device
        library = self._library()
        info = library.hardware(entity_id)
        if user_input is not None:
            self._apply_device_input(entity_id, info, user_input)
            if user_input.get(K_SEARCH):
                await library.async_refresh(force=True)
            return self._done()

        decision = library.data["devices"].get(entity_id) or {}
        overrides = decision.get("overrides") or {}
        current_model = (
            (decision.get("model_key") or MODEL_NONE) if decision.get("model_set") else MODEL_AUTO
        )
        schema: dict[Any, Any] = {
            probatio.Required(K_MODEL, default=current_model): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=self._model_options(info), mode=selector.SelectSelectorMode.DROPDOWN
                )
            ),
            probatio.Required(K_VALIDATED, default=info.validated): bool,
        }
        for name, (low, high, step, unit) in NUMERIC_FIELDS.items():
            value = info.profile.get(name)
            schema[probatio.Optional(name, description={"suggested_value": value})] = (
                selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=low,
                        max=high,
                        step=step,
                        unit_of_measurement=unit,
                        mode=selector.NumberSelectorMode.BOX,
                    )
                )
            )
        for name, choices in (("kind", KINDS), ("led_type", LED_TYPES)):
            schema[
                probatio.Optional(name, description={"suggested_value": info.profile.get(name)})
            ] = selector.SelectSelector(selector.SelectSelectorConfig(options=list(choices)))
        schema[
            probatio.Optional(
                K_UNKNOWN, default=[k for k, v in overrides.items() if v == UNKNOWN_MARK]
            )
        ] = selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(EDITABLE_FIELDS), multiple=True)
        )
        schema[probatio.Optional(K_CLEAR, default=False)] = bool
        schema[probatio.Optional(K_SEARCH, default=False)] = bool
        image = info.model.data.get("image") if info.model else None
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="device",
            data_schema=probatio.Schema(schema),
            description_placeholders={
                "light": self._name(entity_id),
                "status": self._summary_line(entity_id, info).split("→", 1)[-1].strip(),
                "image": f"![product]({image})" if image else self._dt("hw_no_image"),
                "details": self._details(info),
            },
        )

    def _apply_device_input(
        self, entity_id: str, info: HardwareInfo, user_input: dict[str, Any]
    ) -> None:
        library = self._library()
        model = user_input.get(K_MODEL, MODEL_AUTO)
        if model == MODEL_AUTO:
            if (library.data["devices"].get(entity_id) or {}).get("model_set"):
                library.reset_model(entity_id)
        elif model == MODEL_NONE:
            library.set_model(entity_id, None)
        elif model != (info.model.key if info.model else None) or info.model_source != "user":
            library.set_model(entity_id, model)
        if user_input.get(K_CLEAR):
            for name in EDITABLE_FIELDS:
                library.set_override(entity_id, name, None)
        else:
            unknown = set(user_input.get(K_UNKNOWN) or [])
            # recompute after a model change, without the user's corrections
            base = library.hardware(entity_id).profile
            for name in EDITABLE_FIELDS:
                if name in unknown:
                    library.set_override(entity_id, name, UNKNOWN_MARK)
                    continue
                value = user_input.get(name)
                item = base.values.get(name)
                current = None if item is None else item.value
                if value in (None, ""):
                    if item is not None and item.confidence in (
                        Confidence.USER,
                        Confidence.UNKNOWN,
                    ):
                        library.set_override(entity_id, name, None)
                    continue
                if (item is not None and item.confidence is Confidence.UNKNOWN) or current != value:
                    library.set_override(entity_id, name, value)
        library.validate(entity_id, bool(user_input.get(K_VALIDATED)))

    # -------------------------------------------------------------- settings

    async def async_step_device_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Online library and status."""
        library = self._library()
        result = ""
        if user_input is not None:
            library.set_online(user_input[K_ONLINE])
            if not user_input.get(K_REFRESH):
                return self._done()
            # Stay on the screen and say what happened.
            status = await library.async_refresh(force=True)
            reason = library.last_refresh[1] if library.last_refresh else None
            result = self._dt(f"lib_{status}", reason=reason or "—", url=LIBRARY_URL)
        remote = library.data.get("remote") or {}
        return self.async_show_form(  # type: ignore[attr-defined]
            step_id="device_settings",
            data_schema=probatio.Schema(
                {
                    probatio.Required(K_ONLINE, default=library.online_enabled): bool,
                    probatio.Optional(K_REFRESH, default=False): bool,
                }
            ),
            description_placeholders={
                "bundled": str(library.bundled.version),
                "downloaded": str(remote.get("version", "—")),
                "fetched": str(remote.get("fetched_at", "—"))[:16].replace("T", " "),
                "models": str(len(library.catalog.models)),
                "result": result,
            },
        )
