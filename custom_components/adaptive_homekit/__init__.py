# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptive HomeKit Bridge.

Exposes Home Assistant lights to Apple Home as HomeKit accessories with full
support for Apple's *Adaptive Lighting*, which the built-in HomeKit Bridge
integration does not implement.
"""

from __future__ import annotations

from http import HTTPStatus
import io
import logging
import os

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration
import probatio

from .bridge import AdaptiveHomeKitBridge, persist_file_path
from .brightness_curve import BrightnessCurve, CurveError
from .brightness_profiles import default_config, migrate_config
from .const import (
    ATTR_ENTRY_ID,
    ATTR_MINUTES,
    CONF_ADAPTIVE_BRIGHTNESS,
    DOMAIN,
    SERVICE_DISABLE_ADAPTIVE_LIGHTING,
    SERVICE_RESET_PAIRING,
    SERVICE_RESUME_ADAPTIVE_BRIGHTNESS,
    SERVICE_SUSPEND_ADAPTIVE_BRIGHTNESS,
)
from .curve_svg import render_curve_svg
from .device_library import DeviceLibrary
from .entity import bridge_device_info
from .interventions import SOURCE_SERVICE
from .options import migrate_to_1_4, needs_reload
from .storage import BridgeStorage

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR, Platform.SWITCH]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type AdaptiveHomeKitConfigEntry = ConfigEntry[AdaptiveHomeKitBridge]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration (services and QR code view)."""
    library = DeviceLibrary(hass)
    await library.async_load()
    library.async_listen_registries()  # lives as long as Home Assistant
    hass.data.setdefault(DOMAIN, {})["library"] = library
    hass.http.register_view(PairingQRView())
    hass.http.register_view(CurveView())
    _async_register_services(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate older configurations (nothing is lost, new settings get defaults)."""
    if entry.version > 1:
        return False  # downgrade from a future version
    if entry.minor_version < 2:
        # 0.4: Adaptive Brightness. Disabled by default so that upgrading never
        # changes the brightness of anyone's lights by surprise.
        options = dict(entry.options)
        options.setdefault(CONF_ADAPTIVE_BRIGHTNESS, default_config())
        hass.config_entries.async_update_entry(entry, options=options, minor_version=2)
        _LOGGER.info("Migrated %s to configuration 1.2 (Adaptive Brightness)", entry.title)
    if entry.minor_version < 3:
        # 0.8: solar engine, new functional profiles.
        options = dict(entry.options)
        options[CONF_ADAPTIVE_BRIGHTNESS] = migrate_config(
            options.get(CONF_ADAPTIVE_BRIGHTNESS) or default_config()
        )
        hass.config_entries.async_update_entry(entry, options=options, minor_version=3)
        _LOGGER.info("Migrated %s to configuration 1.3 (solar Adaptive Brightness)", entry.title)
    if entry.minor_version < 4:
        # 0.9: one section for every per-light setting.
        hass.config_entries.async_update_entry(
            entry, options=migrate_to_1_4(entry.options), minor_version=4
        )
        _LOGGER.info("Migrated %s to configuration 1.4 (per-light settings)", entry.title)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: AdaptiveHomeKitConfigEntry) -> bool:
    """Set up a bridge from a config entry."""
    integration = await async_get_integration(hass, DOMAIN)
    bridge = AdaptiveHomeKitBridge(hass, entry, str(integration.version or "0"))
    bridge.options_snapshot = dict(entry.options)
    await bridge.async_setup()
    entry.runtime_data = bridge
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    # Register the bridge device first: room and fallback light devices hang under it.
    bridge.device_id = (
        dr.async_get(hass)
        .async_get_or_create(config_entry_id=entry.entry_id, **bridge_device_info(bridge))
        .id
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AdaptiveHomeKitConfigEntry) -> bool:
    """Unload a config entry."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove all stored data of a deleted bridge."""
    await BridgeStorage(hass, entry.entry_id).async_remove()
    await hass.async_add_executor_job(_remove_file, persist_file_path(hass, entry.entry_id))


def _remove_file(path: str) -> None:
    if os.path.exists(path):
        os.remove(path)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Options changed: apply Adaptive Brightness live, reload for the rest.

    Editing brightness curves must not restart the HomeKit server (which would
    briefly disconnect every Apple device), so those changes are applied live.
    """
    bridge: AdaptiveHomeKitBridge = entry.runtime_data
    reload = needs_reload(bridge.options_snapshot, entry.options)
    bridge.options_snapshot = dict(entry.options)
    if not reload:
        bridge.async_brightness_config_changed()
        return
    await hass.config_entries.async_reload(entry.entry_id)


def _loaded_bridges(hass: HomeAssistant) -> list[AdaptiveHomeKitBridge]:
    return [entry.runtime_data for entry in hass.config_entries.async_loaded_entries(DOMAIN)]


@callback
def _async_register_services(hass: HomeAssistant) -> None:
    async def _reset_pairing(call: ServiceCall) -> None:
        entry_id = call.data[ATTR_ENTRY_ID]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(f"Unknown bridge {entry_id}")
        if entry.state is ConfigEntryState.LOADED:
            await entry.runtime_data.async_reset_pairing()
        else:
            await hass.async_add_executor_job(_remove_file, persist_file_path(hass, entry_id))
        await hass.config_entries.async_reload(entry_id)

    async def _disable_adaptive(call: ServiceCall) -> None:
        entity_ids = set(call.data[ATTR_ENTITY_ID])
        for bridge in _loaded_bridges(hass):
            for entity_id in entity_ids & bridge.accessories.keys():
                bridge.accessories[entity_id].disable_adaptive_lighting("service call")

    def _brightness_controllers(call: ServiceCall) -> list:
        entity_ids = set(call.data[ATTR_ENTITY_ID])
        return [
            bridge.accessories[entity_id].brightness
            for bridge in _loaded_bridges(hass)
            for entity_id in entity_ids & bridge.accessories.keys()
            if bridge.accessories[entity_id].brightness is not None
        ]

    async def _resume_brightness(call: ServiceCall) -> None:
        for controller in _brightness_controllers(call):
            controller.resume("service call")

    async def _suspend_brightness(call: ServiceCall) -> None:
        for controller in _brightness_controllers(call):
            controller.suspend("service call", SOURCE_SERVICE, call.data.get(ATTR_MINUTES))

    hass.services.async_register(
        DOMAIN,
        SERVICE_RESUME_ADAPTIVE_BRIGHTNESS,
        _resume_brightness,
        schema=probatio.Schema({probatio.Required(ATTR_ENTITY_ID): cv.entity_ids}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SUSPEND_ADAPTIVE_BRIGHTNESS,
        _suspend_brightness,
        schema=probatio.Schema(
            {
                probatio.Required(ATTR_ENTITY_ID): cv.entity_ids,
                probatio.Optional(ATTR_MINUTES): probatio.All(
                    probatio.Coerce(float), probatio.Range(min=1, max=1440)
                ),
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_RESET_PAIRING,
        _reset_pairing,
        schema=probatio.Schema({probatio.Required(ATTR_ENTRY_ID): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DISABLE_ADAPTIVE_LIGHTING,
        _disable_adaptive,
        schema=probatio.Schema({probatio.Required(ATTR_ENTITY_ID): cv.entity_ids}),
    )


class PairingQRView(HomeAssistantView):
    """Serve the pairing QR code (protected by a random per-start token)."""

    url = f"/api/{DOMAIN}/pairingqr"
    name = f"api:{DOMAIN}:pairingqr"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Return the QR code as SVG."""
        hass: HomeAssistant = request.app["hass"]
        entry_id, _, token = request.query_string.partition("-")
        entry = hass.config_entries.async_get_entry(entry_id)
        bridge = getattr(entry, "runtime_data", None) if entry else None
        if (
            not isinstance(bridge, AdaptiveHomeKitBridge)
            or not token
            or token != bridge.qr_token
            or bridge.setup_uri is None
        ):
            return web.Response(status=HTTPStatus.FORBIDDEN)
        svg = await hass.async_add_executor_job(_make_qr_svg, bridge.setup_uri)
        if svg is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.Response(body=svg, content_type="image/svg+xml")


def _make_qr_svg(data: str) -> bytes | None:
    try:
        import pyqrcode  # noqa: PLC0415
    except ImportError:
        return None
    buffer = io.BytesIO()
    pyqrcode.create(data).svg(buffer, scale=6)
    return buffer.getvalue()


class CurveView(HomeAssistantView):
    """Render a brightness curve as SVG (shown inside the configuration forms).

    The curve is passed in the query (``points=07:00 50;12:00 100``) so that a
    curve being edited can be previewed before it is saved. Protected by the
    per-start token of a loaded bridge (images in forms are fetched without
    the Home Assistant auth header).
    """

    url = f"/api/{DOMAIN}/curve"
    name = f"api:{DOMAIN}:curve"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Return the SVG chart."""
        hass: HomeAssistant = request.app["hass"]
        token = request.query.get("token", "")
        if not token or not any(bridge.qr_token == token for bridge in _loaded_bridges(hass)):
            return web.Response(status=HTTPStatus.FORBIDDEN)
        try:
            curve = BrightnessCurve.parse(request.query.get("points", ""))
        except CurveError:
            return web.Response(status=HTTPStatus.BAD_REQUEST)
        marker = request.query.get("now")
        svg = render_curve_svg(
            curve,
            now_minute=int(marker) if marker and marker.isdigit() else None,
            minimum=_float(request.query.get("min")),
            maximum=_float(request.query.get("max")),
            show_points=request.query.get("smooth") != "1",
            sun=_sun_samples(request.query.get("sun")),
        )
        return web.Response(
            body=svg.encode(), content_type="image/svg+xml", headers={"Cache-Control": "no-store"}
        )


def _sun_samples(value: str | None) -> list[tuple[int, float]] | None:
    """``sun=0:-40.1,15:-39.8,…`` (local minute: elevation)."""
    if not value:
        return None
    samples = []
    for item in value.split(",")[:300]:
        minute, _sep, elevation = item.partition(":")
        try:
            samples.append((int(minute) % 1440, float(elevation)))
        except ValueError:
            return None
    return sorted(samples) or None


def _float(value: str | None) -> float | None:
    try:
        return None if value is None else float(value)
    except ValueError:
        return None
