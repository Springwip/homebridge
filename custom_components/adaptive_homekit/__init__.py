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
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration
import voluptuous as vol

from .bridge import AdaptiveHomeKitBridge, persist_file_path
from .const import (
    ATTR_ENTRY_ID,
    DOMAIN,
    SERVICE_DISABLE_ADAPTIVE_LIGHTING,
    SERVICE_RESET_PAIRING,
)
from .storage import BridgeStorage

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR, Platform.SWITCH]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type AdaptiveHomeKitConfigEntry = ConfigEntry[AdaptiveHomeKitBridge]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the integration (services and QR code view)."""
    hass.http.register_view(PairingQRView())
    _async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: AdaptiveHomeKitConfigEntry) -> bool:
    """Set up a bridge from a config entry."""
    integration = await async_get_integration(hass, DOMAIN)
    bridge = AdaptiveHomeKitBridge(hass, entry, str(integration.version or "0"))
    await bridge.async_setup()
    entry.runtime_data = bridge
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AdaptiveHomeKitConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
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
    """Options changed: restart the bridge with the new configuration."""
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

    hass.services.async_register(
        DOMAIN,
        SERVICE_RESET_PAIRING,
        _reset_pairing,
        schema=vol.Schema({vol.Required(ATTR_ENTRY_ID): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_DISABLE_ADAPTIVE_LIGHTING,
        _disable_adaptive,
        schema=vol.Schema({vol.Required(ATTR_ENTITY_ID): cv.entity_ids}),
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
