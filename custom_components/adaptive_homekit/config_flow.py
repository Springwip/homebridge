# SPDX-License-Identifier: GPL-3.0-or-later
"""Config and options flow for Adaptive HomeKit Bridge."""

from __future__ import annotations

import socket
from typing import Any

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
import probatio

from .brightness_flow import BrightnessOptionsMixin
from .brightness_profiles import default_config
from .const import (
    CONF_ADAPTIVE_BRIGHTNESS,
    CONF_ADAPTIVE_LIGHTING,
    CONF_ADVERTISE_IP,
    CONF_BRIDGE_ENABLED,
    CONF_BRIDGE_NAME,
    CONF_DETECT_EXTERNAL_CHANGES,
    CONF_EMULATE_COLOR_TEMP,
    CONF_ENTITIES,
    CONF_LIGHTS,
    CONF_MAX_KELVIN,
    CONF_MIN_KELVIN,
    CONF_MIN_MIRED_DELTA,
    CONF_PORT,
    CONF_TEMPERATURE_OFFSET,
    CONF_TRANSITION,
    DEFAULT_BRIDGE_NAME,
    DEFAULT_DETECT_EXTERNAL_CHANGES,
    DEFAULT_MIN_MIRED_DELTA,
    DEFAULT_PORT,
    DEFAULT_TRANSITION,
    DOMAIN,
    MAX_BRIDGED_ACCESSORIES,
)
from .device_flow import DeviceOptionsMixin
from .helpers import capabilities_table, native_homekit_conflicts
from .options import all_homekit_light_settings, with_homekit_light_settings

CONF_LIGHT = "light"

LIGHT_SELECTOR = selector.EntitySelector(
    selector.EntitySelectorConfig(domain=LIGHT_DOMAIN, multiple=True)
)


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", port))
        except OSError:
            return False
    return True


def _validate_entities(hass: HomeAssistant, entities: list[str]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not entities:
        errors[CONF_ENTITIES] = "no_entities"
    elif len(entities) > MAX_BRIDGED_ACCESSORIES:
        errors[CONF_ENTITIES] = "too_many_entities"
    return errors


class AdaptiveHomeKitConfigFlow(ConfigFlow, domain=DOMAIN):
    """Create a bridge."""

    VERSION = 1
    MINOR_VERSION = 4

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options flow."""
        return AdaptiveHomeKitOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Bridge name and port."""
        errors: dict[str, str] = {}
        used_ports = {entry.data.get(CONF_PORT) for entry in self._async_current_entries()}
        default_port = DEFAULT_PORT
        while default_port in used_ports:
            default_port += 1
        if user_input is not None:
            port = user_input[CONF_PORT]
            if port in used_ports or not await self.hass.async_add_executor_job(
                _port_available, port
            ):
                errors[CONF_PORT] = "port_in_use"
            else:
                self._data = user_input
                return await self.async_step_entities()
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_BRIDGE_NAME, default=DEFAULT_BRIDGE_NAME): str,
                    probatio.Required(CONF_PORT, default=default_port): probatio.All(
                        probatio.Coerce(int), probatio.Range(min=1024, max=65535)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the lights to expose."""
        errors: dict[str, str] = {}
        if user_input is not None:
            entities = user_input[CONF_ENTITIES]
            errors = _validate_entities(self.hass, entities)
            if not errors:
                return self.async_create_entry(
                    title=self._data[CONF_BRIDGE_NAME],
                    data=self._data,
                    options={
                        CONF_ENTITIES: entities,
                        CONF_BRIDGE_ENABLED: True,
                        CONF_TRANSITION: DEFAULT_TRANSITION,
                        CONF_MIN_MIRED_DELTA: DEFAULT_MIN_MIRED_DELTA,
                        CONF_DETECT_EXTERNAL_CHANGES: DEFAULT_DETECT_EXTERNAL_CHANGES,
                        CONF_LIGHTS: {},
                        CONF_ADAPTIVE_BRIGHTNESS: default_config(),
                    },
                )
        return self.async_show_form(
            step_id="entities",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ENTITIES, default=[]): LIGHT_SELECTOR}
            ),
            errors=errors,
        )


class AdaptiveHomeKitOptionsFlow(BrightnessOptionsMixin, DeviceOptionsMixin, OptionsFlow):
    """Manage a bridge."""

    def __init__(self) -> None:
        self._light: str | None = None

    @property
    def _options(self) -> dict[str, Any]:
        return dict(self.config_entry.options)

    def _save(self, **changes: Any) -> ConfigFlowResult:
        return self.async_create_entry(data={**self._options, **changes})

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Main menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "overview",
                "entities",
                "light",
                "adaptive_brightness",
                "devices",
                "settings",
            ],
        )

    async def async_step_overview(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Read-only status of the bridge and its lights."""
        if user_input is not None:
            return await self.async_step_init()
        options = self._options
        bridge = getattr(self.config_entry, "runtime_data", None)
        entities = options.get(CONF_ENTITIES, [])
        if bridge is None or not bridge.running:
            status = "stopped" if not options.get(CONF_BRIDGE_ENABLED, True) else "starting"
            paired = "-"
            pincode = "-"
            active = 0
        else:
            status = "running"
            paired = "yes" if bridge.paired else "no"
            pincode = bridge.pincode or "-"
            active = sum(1 for acc in bridge.accessories.values() if acc.adaptive_active)
        return self.async_show_form(
            step_id="overview",
            data_schema=probatio.Schema({}),
            description_placeholders={
                "status": status,
                "paired": paired,
                "pincode": pincode,
                "port": str(self.config_entry.data.get(CONF_PORT)),
                "count": str(len(entities)),
                "active": str(active),
                "lights": capabilities_table(
                    self.hass, entities, all_homekit_light_settings(options)
                ),
            },
        )

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the exposed lights."""
        errors: dict[str, str] = {}
        current = self._options.get(CONF_ENTITIES, [])
        if user_input is not None:
            entities = user_input[CONF_ENTITIES]
            errors = _validate_entities(self.hass, entities)
            if not errors:
                return self._save(**{CONF_ENTITIES: entities})
        conflicts = native_homekit_conflicts(self.hass, current)
        return self.async_show_form(
            step_id="entities",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_ENTITIES, default=current): LIGHT_SELECTOR}
            ),
            errors=errors,
            description_placeholders={
                "lights": capabilities_table(
                    self.hass, current, all_homekit_light_settings(self._options)
                ),
                "conflicts": ", ".join(conflicts) or "none",
            },
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Bridge-wide settings."""
        options = self._options
        if user_input is not None:
            changes = dict(user_input)
            changes[CONF_ADVERTISE_IP] = (changes.get(CONF_ADVERTISE_IP) or "").strip()
            return self._save(**changes)
        return self.async_show_form(
            step_id="settings",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_BRIDGE_ENABLED, default=options.get(CONF_BRIDGE_ENABLED, True)
                    ): bool,
                    probatio.Required(
                        CONF_TRANSITION,
                        default=options.get(CONF_TRANSITION, DEFAULT_TRANSITION),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=30,
                            step=0.5,
                            unit_of_measurement="s",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    probatio.Required(
                        CONF_MIN_MIRED_DELTA,
                        default=options.get(CONF_MIN_MIRED_DELTA, DEFAULT_MIN_MIRED_DELTA),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=50,
                            step=1,
                            unit_of_measurement="mired",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                    probatio.Required(
                        CONF_DETECT_EXTERNAL_CHANGES,
                        default=options.get(
                            CONF_DETECT_EXTERNAL_CHANGES, DEFAULT_DETECT_EXTERNAL_CHANGES
                        ),
                    ): bool,
                    probatio.Optional(
                        CONF_ADVERTISE_IP,
                        description={"suggested_value": options.get(CONF_ADVERTISE_IP, "")},
                    ): str,
                }
            ),
        )

    async def async_step_light(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose a light to configure."""
        entities = self._options.get(CONF_ENTITIES, [])
        if user_input is not None:
            self._light = user_input[CONF_LIGHT]
            return await self.async_step_light_settings()
        return self.async_show_form(
            step_id="light",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_LIGHT): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain=LIGHT_DOMAIN, include_entities=entities
                        )
                    )
                }
            ),
        )

    async def async_step_light_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Per light limitations / adjustments."""
        assert self._light is not None
        all_settings = all_homekit_light_settings(self._options)
        settings = dict(all_settings.get(self._light, {}))
        errors: dict[str, str] = {}
        if user_input is not None:
            min_k = user_input.get(CONF_MIN_KELVIN) or None
            max_k = user_input.get(CONF_MAX_KELVIN) or None
            if min_k and max_k and min_k >= max_k:
                errors["base"] = "invalid_kelvin_range"
            else:
                all_settings[self._light] = {
                    CONF_ADAPTIVE_LIGHTING: user_input[CONF_ADAPTIVE_LIGHTING],
                    CONF_EMULATE_COLOR_TEMP: user_input[CONF_EMULATE_COLOR_TEMP],
                    CONF_MIN_KELVIN: int(min_k) if min_k else None,
                    CONF_MAX_KELVIN: int(max_k) if max_k else None,
                    CONF_TEMPERATURE_OFFSET: int(user_input.get(CONF_TEMPERATURE_OFFSET) or 0),
                }
                return self.async_create_entry(
                    data=with_homekit_light_settings(self._options, all_settings)
                )

        kelvin = selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=1000,
                max=10000,
                step=50,
                unit_of_measurement="K",
                mode=selector.NumberSelectorMode.BOX,
            )
        )
        return self.async_show_form(
            step_id="light_settings",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_ADAPTIVE_LIGHTING,
                        default=settings.get(CONF_ADAPTIVE_LIGHTING, True),
                    ): bool,
                    probatio.Required(
                        CONF_EMULATE_COLOR_TEMP,
                        default=settings.get(CONF_EMULATE_COLOR_TEMP, False),
                    ): bool,
                    probatio.Optional(
                        CONF_MIN_KELVIN,
                        description={"suggested_value": settings.get(CONF_MIN_KELVIN)},
                    ): kelvin,
                    probatio.Optional(
                        CONF_MAX_KELVIN,
                        description={"suggested_value": settings.get(CONF_MAX_KELVIN)},
                    ): kelvin,
                    probatio.Optional(
                        CONF_TEMPERATURE_OFFSET,
                        default=settings.get(CONF_TEMPERATURE_OFFSET, 0),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=-100,
                            max=100,
                            step=1,
                            unit_of_measurement="mired",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders={
                "light": self._light,
                "capabilities": capabilities_table(self.hass, [self._light], all_settings),
            },
        )
