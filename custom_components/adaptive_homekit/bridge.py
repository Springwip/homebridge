"""The HomeKit bridge: HAP server, accessories and Home Assistant wiring."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from datetime import datetime, timedelta
import logging
import os
import secrets
from typing import Any

from homeassistant.components import network, persistent_notification, zeroconf
from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_HOMEASSISTANT_STARTED,
    EVENT_HOMEASSISTANT_STOP,
    SERVICE_TOGGLE,
    SERVICE_TURN_ON,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_interval,
)
from pyhap import util as pyhap_util
from pyhap.accessory import Bridge
from pyhap.accessory_driver import AccessoryDriver
from pyhap.loader import get_loader

from .accessory import LightAccessory
from .adaptive_brightness import BRIGHTNESS_SERVICE_KEYS
from .brightness_profiles import (
    C_ENABLED,
    C_LIGHTS,
    C_ROOMS,
    E_FULL_ELEVATION,
    E_INTERVAL,
    E_SUN_SOURCE,
    F_AREA,
    Conditions,
    EffectiveProfile,
    default_config,
    engine_settings,
    overrides,
    resolve_profile,
)
from .capabilities import LightCapabilities, apply_settings, detect_capabilities
from .compat import referenced_entities
from .const import (
    CONF_ADAPTIVE_BRIGHTNESS,
    CONF_ADVERTISE_IP,
    CONF_BRIDGE_ENABLED,
    CONF_BRIDGE_NAME,
    CONF_DETECT_EXTERNAL_CHANGES,
    CONF_ENTITIES,
    CONF_LIGHT_SETTINGS,
    CONF_MIN_MIRED_DELTA,
    CONF_PORT,
    CONF_TRANSITION,
    DEFAULT_BRIDGE_NAME,
    DEFAULT_DETECT_EXTERNAL_CHANGES,
    DEFAULT_MIN_MIRED_DELTA,
    DEFAULT_PORT,
    DEFAULT_TRANSITION,
    DOMAIN,
    MANUFACTURER,
    MAX_BRIDGED_ACCESSORIES,
    SIGNAL_STATE_UPDATED,
    SIGNAL_SUMMARY_UPDATED,
    SUMMARY_REFRESH_DELAY,
)
from .device_library import get_library
from .helpers import homekit_safe_name
from .storage import BridgeStorage, PersistentIIDManager
from .sun_provider import SunProvider

_LOGGER = logging.getLogger(__name__)

BRIDGE_AID = 1
RESTORE_STAGGER_SECONDS = 0.5
# Adaptive Brightness commands of different lights are spread over time.
BRIGHTNESS_STAGGER_SECONDS = 0.25

# Service data keys that change the colour of a light: a call carrying one of
# them is a manual colour change and must end Adaptive Lighting.
COLOR_SERVICE_KEYS = frozenset(
    {
        "color_temp",
        "color_temp_kelvin",
        "kelvin",
        "hs_color",
        "rgb_color",
        "rgbw_color",
        "rgbww_color",
        "xy_color",
        "color_name",
        "white",
        "effect",
        "profile",
    }
)


def _continuous_update_job(controller: Any) -> Any:
    """Event loop callback (a bare lambda would run in the executor)."""

    @callback
    def _run(_now: Any) -> None:
        controller.async_continuous_update()

    return _run


def persist_file_path(hass: HomeAssistant, entry_id: str) -> str:
    """HAP pairing state file (keys, paired controllers, config version)."""
    return hass.config.path(".storage", f"{DOMAIN}.{entry_id}.hap.json")


class AdaptiveHomeDriver(AccessoryDriver):
    """AccessoryDriver that keeps Home Assistant informed about pairing."""

    def __init__(self, bridge: AdaptiveHomeKitBridge, **kwargs: Any) -> None:
        # Always pass a mac so pyhap does not generate one each time; the real
        # one is restored by load() or generated once below.
        super().__init__(**kwargs, mac="00:00:00:00:00:00")
        self._ah_bridge = bridge

    @pyhap_util.callback
    def pair(self, *args: Any, **kwargs: Any) -> bool:
        """A controller paired."""
        success = super().pair(*args, **kwargs)
        if success:
            self._ah_bridge.async_pairing_changed()
        return success

    @pyhap_util.callback
    def unpair(self, *args: Any, **kwargs: Any) -> None:
        """A controller was removed."""
        super().unpair(*args, **kwargs)
        self._ah_bridge.async_pairing_changed()


class AdaptiveHomeKitBridge:
    """Runs one HomeKit bridge exposing the selected lights."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, version: str) -> None:
        self.hass = hass
        self.entry = entry
        self.entry_id = entry.entry_id
        self.device_id: str | None = None  # bridge device, set at setup
        self.sun = SunProvider(hass)
        self.version = version
        self.storage = BridgeStorage(hass, entry.entry_id)
        self.driver: AdaptiveHomeDriver | None = None
        self.bridge: Bridge | None = None
        self.accessories: dict[str, LightAccessory] = {}
        self.capabilities: dict[str, LightCapabilities] = {}
        self.running = False
        self.qr_token = secrets.token_hex(16)
        self._own_contexts: deque[str] = deque(maxlen=512)
        self._own_context_set: set[str] = set()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._started_listener: CALLBACK_TYPE | None = None
        self._stop_listener: CALLBACK_TYPE | None = None
        self._brightness_tick_unsub: CALLBACK_TYPE | None = None
        self._brightness_pending: list[CALLBACK_TYPE] = []
        self.options_snapshot: dict[str, Any] = dict(entry.options)
        # Caches, cleared when the configuration or the registries change.
        self._cache_config: Any = None
        self._profiles: dict[str, EffectiveProfile] = {}
        self._areas: dict[str, tuple[str | None, str]] = {}
        self._summary_unsub: CALLBACK_TYPE | None = None

    # ----------------------------------------------------------- settings

    @property
    def options(self) -> Mapping[str, Any]:
        """Config entry options (read-only view, not a copy)."""
        return self.entry.options

    @property
    def name(self) -> str:
        """Bridge name."""
        return self.entry.data.get(CONF_BRIDGE_NAME, DEFAULT_BRIDGE_NAME)

    @property
    def port(self) -> int:
        """HAP TCP port."""
        return int(self.entry.data.get(CONF_PORT, DEFAULT_PORT))

    @property
    def enabled(self) -> bool:
        """The bridge is enabled in the options."""
        return bool(self.options.get(CONF_BRIDGE_ENABLED, True))

    @property
    def entity_ids(self) -> list[str]:
        """Selected lights."""
        return list(self.options.get(CONF_ENTITIES, []))[:MAX_BRIDGED_ACCESSORIES]

    @property
    def transition(self) -> float:
        """Transition (seconds) used for adaptive updates."""
        return float(self.options.get(CONF_TRANSITION, DEFAULT_TRANSITION))

    @property
    def min_mired_delta(self) -> int:
        """Smallest temperature change (mired) worth sending to a light."""
        return int(self.options.get(CONF_MIN_MIRED_DELTA, DEFAULT_MIN_MIRED_DELTA))

    @property
    def detect_external_changes(self) -> bool:
        """Disable AL when the colour changes outside HomeKit/HA."""
        return bool(self.options.get(CONF_DETECT_EXTERNAL_CHANGES, DEFAULT_DETECT_EXTERNAL_CHANGES))

    def light_settings(self, entity_id: str) -> dict[str, Any]:
        """Per light settings."""
        return dict(self.options.get(CONF_LIGHT_SETTINGS, {}).get(entity_id, {}))

    # --------------------------------------------------- adaptive brightness

    @property
    def brightness_config(self) -> dict[str, Any]:
        """Adaptive Brightness configuration (profiles, master switch)."""
        return self.options.get(CONF_ADAPTIVE_BRIGHTNESS) or default_config()

    @property
    def brightness_enabled(self) -> bool:
        """Master switch of Adaptive Brightness."""
        return bool(self.brightness_config.get(C_ENABLED, False))

    @property
    def brightness_engine(self) -> dict[str, Any]:
        """Global engine settings (interval, threshold, ...)."""
        return engine_settings(self.brightness_config)

    def brightness_conditions(
        self, when: datetime | None = None, forecast: bool = False
    ) -> Conditions:
        """Sun position and local time for the engine (now, or at ``when``)."""
        engine = self.brightness_engine
        return self.sun.conditions(engine[E_SUN_SOURCE], engine[E_FULL_ELEVATION], when, forecast)

    # ---------------------------------------------------------------- caches

    def _valid_cache(self) -> None:
        """Drop cached profiles when the Adaptive Brightness options changed."""
        config = self.options.get(CONF_ADAPTIVE_BRIGHTNESS)
        if config is not self._cache_config:
            self._cache_config = config
            self._profiles.clear()
            self._areas.clear()

    @callback
    def invalidate_caches(self, _event: Any = None) -> None:
        """Registries changed (areas, devices): recompute rooms and profiles."""
        self._profiles.clear()
        self._areas.clear()

    def light_area(self, entity_id: str) -> tuple[str | None, str]:
        """Room of a light: manual association > entity area > device area."""
        self._valid_cache()
        if (cached := self._areas.get(entity_id)) is None:
            cached = self._areas[entity_id] = self._find_area(entity_id)
        return cached

    def _find_area(self, entity_id: str) -> tuple[str | None, str]:
        manual = ((self.brightness_config.get(C_LIGHTS) or {}).get(entity_id) or {}).get(F_AREA)
        if manual:
            return manual, "manual"
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None:
            return None, "none"
        if entry.area_id:
            return entry.area_id, "entity"
        if entry.device_id and (device := dr.async_get(self.hass).async_get(entry.device_id)):
            if device.area_id:
                return device.area_id, "device"
        return None, "none"

    def light_capabilities(self, entity_id: str) -> LightCapabilities | None:
        """Capabilities of a light (accessory, cache, or current state)."""
        if (accessory := self.accessories.get(entity_id)) is not None:
            return accessory.caps
        if (cached := self.storage.get_capabilities(entity_id)) is not None:
            return LightCapabilities.from_dict(cached)
        state = self.hass.states.get(entity_id)
        if state is not None and state.attributes.get("supported_color_modes"):
            return detect_capabilities(state, self.light_settings(entity_id))
        return None

    def exposed_rooms(self) -> list[str]:
        """Areas that contain at least one exposed light."""
        rooms = {self.light_area(e)[0] for e in self.entity_ids}
        return sorted(r for r in rooms if r)

    def room_lights(self, area_id: str) -> list[str]:
        """Exposed lights of a room."""
        return [e for e in self.entity_ids if self.light_area(e)[0] == area_id]

    def room_status(self, area_id: str) -> dict[str, Any]:
        """Aggregated adaptive state of a room."""
        lights = self.room_lights(area_id)
        compatible, al_active, ab_active, suspended = [], [], [], []
        for entity_id in lights:
            caps = self.light_capabilities(entity_id)
            if caps is not None and (caps.supports_brightness or caps.offers_adaptive_lighting):
                compatible.append(entity_id)
            accessory = self.accessories.get(entity_id)
            if accessory is None:
                continue
            if accessory.adaptive_active:
                al_active.append(entity_id)
            controller = accessory.brightness
            if controller is not None and controller.controlling:
                ab_active.append(entity_id)
            if controller is not None and controller.active and controller.suspended:
                suspended.append(entity_id)
        adaptive = set(al_active) | set(ab_active)
        if not adaptive:
            state = "suspended" if suspended else "inactive"
        elif compatible and adaptive >= set(compatible):
            state = "active"
        else:
            state = "partial"
        config = self.brightness_config
        profile = self.room_profile(area_id)
        custom = bool(overrides((config.get(C_ROOMS) or {}).get(area_id)))
        target = profile.target(self.brightness_conditions())
        return {
            "state": state,
            "lights": lights,
            "compatible": compatible,
            "adaptive_lighting": al_active,
            "adaptive_brightness": ab_active,
            "suspended": suspended,
            "profile": "room" if custom else "global",
            "target": target.final,
            "min_brightness": profile.min_brightness,
            "max_brightness": profile.max_brightness,
            "source": target.source,
            "sun_elevation": target.sun.elevation if target.sun else None,
            "daylight": round(target.daylight.value, 3) if target.daylight else None,
            "night_weight": round(target.night_weight, 3),
        }

    def brightness_profile(self, entity_id: str) -> EffectiveProfile:
        """Effective Adaptive Brightness profile of a light (cached)."""
        self._valid_cache()
        if (profile := self._profiles.get(entity_id)) is None:
            area_id = self.light_area(entity_id)[0]
            profile = resolve_profile(self.brightness_config, entity_id, area_id)
            self._profiles[entity_id] = profile
        return profile

    def room_profile(self, area_id: str) -> EffectiveProfile:
        """Effective profile of a room (no light-level settings, cached)."""
        self._valid_cache()
        key = f"area:{area_id}"
        if (profile := self._profiles.get(key)) is None:
            profile = self._profiles[key] = resolve_profile(self.brightness_config, "", area_id)
        return profile

    # -------------------------------------------------------------- refreshes

    @callback
    def async_refresh_all(self) -> None:
        """Every entity of the bridge (configuration, start / stop, engine tick)."""
        async_dispatcher_send(self.hass, SIGNAL_STATE_UPDATED.format(self.entry_id))

    @callback
    def async_summary_changed(self) -> None:
        """A light changed: refresh the global and room entities, coalesced."""
        if self._summary_unsub is not None:
            return

        @callback
        def _refresh(_now: Any) -> None:
            self._summary_unsub = None
            async_dispatcher_send(self.hass, SIGNAL_SUMMARY_UPDATED.format(self.entry_id))

        self._summary_unsub = async_call_later(self.hass, SUMMARY_REFRESH_DELAY, _refresh)

    @callback
    def _async_start_brightness_engine(self) -> None:
        """(Re)start the periodic evaluation."""
        if self._brightness_tick_unsub:
            self._brightness_tick_unsub()
            self._brightness_tick_unsub = None
        if not self.running or not self.brightness_enabled:
            return
        interval = max(10, int(self.brightness_engine[E_INTERVAL]))
        self._brightness_tick_unsub = async_track_time_interval(
            self.hass, self._async_brightness_tick, timedelta(seconds=interval)
        )

    @callback
    def _async_brightness_tick(self, _now: Any = None) -> None:
        """Evaluate every light, spreading the commands over a few seconds."""
        for unsub in self._brightness_pending:
            unsub()
        self._brightness_pending.clear()
        controllers = [
            acc.brightness for acc in self.accessories.values() if acc.brightness is not None
        ]
        for index, controller in enumerate(controllers):
            if index == 0:
                controller.async_continuous_update()
                continue
            self._brightness_pending.append(
                async_call_later(
                    self.hass,
                    index * BRIGHTNESS_STAGGER_SECONDS,
                    _continuous_update_job(controller),
                )
            )
        self.async_refresh_all()

    @callback
    def _async_schedule_library_refresh(self) -> None:
        """Download the model library only if some light is not identified."""
        library = get_library(self.hass)
        if library is None or not library.online_enabled or not library.is_stale():
            return
        if not library.needs_lookup(list(self.accessories)):
            return
        self.entry.async_create_background_task(
            self.hass, library.async_refresh(), "adaptive_homekit library refresh"
        )

    @callback
    def async_brightness_config_changed(self) -> None:
        """Only Adaptive Brightness settings changed: apply them live."""
        self.invalidate_caches()
        self._async_start_brightness_engine()
        self._async_schedule_library_refresh()
        if self.running and self.brightness_enabled:
            self._async_brightness_tick()
        self.async_refresh_all()

    # ------------------------------------------------- own command tracking

    def register_own_context(self, context: Context) -> None:
        """Remember a context used for a command sent by the bridge."""
        if len(self._own_contexts) == self._own_contexts.maxlen:
            self._own_context_set.discard(self._own_contexts[0])
        self._own_contexts.append(context.id)
        self._own_context_set.add(context.id)

    def is_own_context(self, context: Context | None) -> bool:
        """Return True if ``context`` comes from a command of the bridge.

        Parent contexts are deliberately ignored: an automation *triggered by*
        one of our updates that then changes the colour is a manual change.
        """
        return context is not None and context.id in self._own_context_set

    # ------------------------------------------------------------ lifecycle

    async def async_setup(self) -> None:
        """Load storage and start once Home Assistant is running."""
        await self.storage.async_load()
        for event in (er.EVENT_ENTITY_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED):
            self.entry.async_on_unload(self.hass.bus.async_listen(event, self.invalidate_caches))
        if not self.enabled:
            _LOGGER.info("%s is disabled in the options", self.name)
            return
        if self.hass.state is CoreState.running:
            await self.async_start()
        else:

            async def _start(_event: Event) -> None:
                self._started_listener = None
                await self.async_start()

            self._started_listener = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, _start
            )

    async def async_start(self) -> None:
        """Create the HAP driver and accessories, then start serving."""
        if self.running:
            return
        hass = self.hass
        persist_file = persist_file_path(hass, self.entry_id)
        advertise = self.options.get(CONF_ADVERTISE_IP) or None
        advertise_ips = (
            [advertise] if advertise else await network.async_get_announce_addresses(hass)
        )
        async_zc = await zeroconf.async_get_async_instance(hass)
        # Loading the HAP service/characteristic catalogue reads JSON files:
        # do it in the executor, never in the event loop.
        loader = await hass.async_add_executor_job(get_loader)
        self.driver = AdaptiveHomeDriver(
            self,
            loader=loader,
            loop=hass.loop,
            address=["0.0.0.0"],
            port=self.port,
            persist_file=persist_file,
            advertised_address=advertise_ips,
            async_zeroconf_instance=async_zc,
            zeroconf_server=f"adaptive-homekit-{self.entry_id[-8:].lower()}-hap.local.",
        )
        if await hass.async_add_executor_job(os.path.exists, persist_file):
            await hass.async_add_executor_job(self.driver.load)
        else:
            self.driver.state.mac = pyhap_util.generate_mac()

        self.bridge = Bridge(
            self.driver,
            homekit_safe_name(self.name, "Adaptive Bridge"),
            iid_manager=PersistentIIDManager(self.storage, BRIDGE_AID),
        )
        self.bridge.set_info_service(
            firmware_revision=self.version,
            manufacturer=MANUFACTURER,
            model="Bridge",
            serial_number=self.entry_id,
        )
        for entity_id in self.entity_ids:
            self._async_create_accessory(entity_id)
        # add_accessory() loads / writes the pairing file: keep it off the loop
        await hass.async_add_executor_job(self.driver.add_accessory, self.bridge)

        self._unsubs.append(
            async_track_state_change_event(hass, self.entity_ids, self._async_state_changed)
        )
        self._unsubs.append(
            hass.bus.async_listen(
                EVENT_CALL_SERVICE, self._async_service_called, self._service_event_filter
            )
        )
        await self.driver.async_start()
        self.running = True
        for index, accessory in enumerate(self.accessories.values()):
            accessory.async_start(delay=(index % 30) * RESTORE_STAGGER_SECONDS)
        self._stop_listener = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_hass_stop
        )
        self._async_start_brightness_engine()
        _LOGGER.info(
            "%s started on port %s with %d lights (%d with Adaptive Lighting)",
            self.name,
            self.port,
            len(self.accessories),
            sum(1 for acc in self.accessories.values() if acc.adaptive is not None),
        )
        self.async_pairing_changed()

    async def _async_hass_stop(self, _event: Event) -> None:
        """Home Assistant shuts down: unregister from mDNS cleanly."""
        self._stop_listener = None
        await self.async_stop()

    async def async_stop(self) -> None:
        """Stop the HAP server and all timers."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for unsub in self._brightness_pending:
            unsub()
        self._brightness_pending.clear()
        for name in (
            "_started_listener",
            "_stop_listener",
            "_brightness_tick_unsub",
            "_summary_unsub",
        ):
            if (listener := getattr(self, name)) is not None:
                listener()
                setattr(self, name, None)
        for accessory in self.accessories.values():
            accessory.async_shutdown()
        if self.driver is not None and self.running:
            # aio_stop_event only exists once the HAP server really started
            if getattr(self.driver, "aio_stop_event", None) is not None:
                await self.driver.async_stop()
        self.running = False
        await self.storage.async_save()
        self.async_refresh_all()

    # ---------------------------------------------------------- accessories

    def _registry_key(self, entity_id: str) -> str:
        entry = er.async_get(self.hass).async_get(entity_id)
        if entry is None:
            return entity_id
        # migrate an aid allocated while the entity was not registered yet
        self.storage.rekey_aid(entity_id, entry.id)
        return entry.id

    def _capabilities_for(self, entity_id: str) -> LightCapabilities | None:
        settings = self.light_settings(entity_id)
        state = self.hass.states.get(entity_id)
        if state is not None and state.attributes.get("supported_color_modes"):
            caps = detect_capabilities(state, settings)
            self.storage.set_capabilities(entity_id, caps.as_dict())
            return caps
        cached = self.storage.get_capabilities(entity_id)
        if cached is not None:
            # The light is not loaded (yet): keep the accessory as it was so
            # the Home app keeps its room, name and automations.
            caps = LightCapabilities.from_dict(cached)
            apply_settings(caps, settings)
            return caps
        if state is None:
            _LOGGER.warning("%s does not exist yet; it will be added once it does", entity_id)
            return None
        caps = detect_capabilities(state, settings)  # on/off only light
        self.storage.set_capabilities(entity_id, caps.as_dict())
        return caps

    @callback
    def _async_create_accessory(self, entity_id: str) -> LightAccessory | None:
        assert self.bridge is not None and self.driver is not None
        caps = self._capabilities_for(entity_id)
        if caps is None:
            return None
        self.capabilities[entity_id] = caps
        aid = self.storage.get_or_allocate_aid(self._registry_key(entity_id))
        accessory = LightAccessory(self, caps, aid, PersistentIIDManager(self.storage, aid))
        accessory.restore_adaptive_lighting(self.storage.get_transition(entity_id))
        self.bridge.add_accessory(accessory)
        self.accessories[entity_id] = accessory
        return accessory

    @callback
    def _async_rebuild_accessory(self, entity_id: str) -> None:
        """Rebuild an accessory whose capabilities changed."""
        assert self.bridge is not None and self.driver is not None
        old = self.accessories.pop(entity_id, None)
        if old is not None:
            old.async_shutdown()
            self.bridge.accessories.pop(old.aid, None)
        accessory = self._async_create_accessory(entity_id)
        self.driver.config_changed()
        if accessory is not None:
            accessory.async_start()
        self.async_refresh_all()

    # ---------------------------------------------------------------- events

    @callback
    def _async_state_changed(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        new_state = event.data["new_state"]
        accessory = self.accessories.get(entity_id)
        if accessory is None:
            if new_state is not None and self.running:
                self._async_rebuild_accessory(entity_id)
            return
        if new_state is not None and new_state.attributes.get("supported_color_modes"):
            caps = detect_capabilities(new_state, self.light_settings(entity_id))
            if caps.structure_key != accessory.caps.structure_key:
                _LOGGER.info("%s: capabilities changed, rebuilding accessory", entity_id)
                self.storage.set_capabilities(entity_id, caps.as_dict())
                self._async_rebuild_accessory(entity_id)
                return
        accessory.async_update_state(event.data["old_state"], new_state)

    @callback
    def _service_event_filter(self, event_data: Any) -> bool:
        return event_data.get("domain") == LIGHT_DOMAIN and event_data.get("service") in (
            SERVICE_TURN_ON,
            SERVICE_TOGGLE,
        )

    @callback
    def _async_service_called(self, event: Event) -> None:
        """Detect colour changes requested through Home Assistant.

        UI, automations, scripts, scenes, voice assistants... all go through
        ``light.turn_on``. A call carrying colour data that does not come from
        the bridge is a manual change and ends Adaptive Lighting, which is
        exactly what a native HomeKit bulb does.
        """
        if self.is_own_context(event.context):
            return
        service_data = event.data.get("service_data") or {}
        color = bool(COLOR_SERVICE_KEYS.intersection(service_data))
        brightness = bool(BRIGHTNESS_SERVICE_KEYS.intersection(service_data))
        if not color and not brightness:
            return
        try:
            targets = referenced_entities(self.hass, dict(service_data))
        except Exception:
            _LOGGER.debug("Could not resolve service targets", exc_info=True)
            return
        for entity_id in targets & self.accessories.keys():
            accessory = self.accessories[entity_id]
            if color:
                accessory.disable_adaptive_lighting("colour changed from Home Assistant")
            if brightness and accessory.brightness is not None:
                accessory.brightness.service_called(event.context)

    # --------------------------------------------------------------- pairing

    @property
    def paired(self) -> bool:
        """At least one HomeKit controller is paired."""
        return bool(self.driver and self.driver.state.paired)

    @property
    def pincode(self) -> str | None:
        """Setup code (XXX-XX-XXX)."""
        if self.driver is None:
            return None
        return self.driver.state.pincode.decode()

    @property
    def setup_uri(self) -> str | None:
        """X-HM:// setup URI (for the QR code)."""
        if self.driver is None or self.bridge is None:
            return None
        try:
            return self.bridge.xhm_uri()
        except NameError:  # HAP-python needs the optional "base36" package
            _LOGGER.warning("Cannot build the pairing QR code: base36 is not installed")
            return None

    @property
    def connected_controllers(self) -> int:
        """Number of open HAP connections."""
        if self.driver is None or not self.running:
            return 0
        server = getattr(self.driver, "http_server", None)
        connections = getattr(server, "connections", None) or {}
        return len(connections)

    @callback
    def async_pairing_changed(self) -> None:
        """Show or dismiss the pairing notification."""
        notification_id = f"{DOMAIN}_{self.entry_id}_pairing"
        if self.paired:
            persistent_notification.async_dismiss(self.hass, notification_id)
        elif self.running:
            _LOGGER.debug(
                "%s is not paired: setup code %s, setup URI %s",
                self.name,
                self.pincode,
                self.setup_uri,
            )
            qr = f"/api/{DOMAIN}/pairingqr?{self.entry_id}-{self.qr_token}"
            persistent_notification.async_create(
                self.hass,
                (
                    f"To add **{self.name}** to Apple Home, scan this QR code or "
                    f"enter the setup code **{self.pincode}**.\n\n"
                    f"![HomeKit QR code]({qr})\n\n"
                    "Adaptive Lighting requires a home hub (HomePod or Apple TV) "
                    "in your home."
                ),
                f"{self.name}: HomeKit pairing",
                notification_id,
            )
        self.async_refresh_all()

    async def async_reset_pairing(self) -> None:
        """Forget all HomeKit controllers and generate new pairing keys."""
        await self.async_stop()
        path = persist_file_path(self.hass, self.entry_id)
        if await self.hass.async_add_executor_job(os.path.exists, path):
            await self.hass.async_add_executor_job(os.remove, path)

    # ----------------------------------------------------------- diagnostics

    def diagnostics(self) -> dict[str, Any]:
        """Diagnostic data (without secrets)."""
        return {
            "name": self.name,
            "port": self.port,
            "enabled": self.enabled,
            "running": self.running,
            "paired": self.paired,
            "connected_controllers": self.connected_controllers,
            "config_version": self.driver.state.config_version if self.driver else None,
            "accessories": {
                entity_id: accessory.diagnostics()
                for entity_id, accessory in self.accessories.items()
            },
            "missing": [e for e in self.entity_ids if e not in self.accessories],
            "adaptive_brightness": {
                "enabled": self.brightness_enabled,
                "engine": self.brightness_engine,
                # Elevation and phase only: no coordinates, no event times.
                "sun": _sun_summary(self.brightness_conditions().sun),
            },
            "hardware": (
                {e: library.hardware(e).as_dict() for e in self.accessories}
                if (library := get_library(self.hass))
                else None
            ),
        }


def _sun_summary(sun: Any) -> dict[str, Any] | None:
    if sun is None:
        return None
    return {"elevation": round(sun.elevation, 1), "phase": sun.phase, "source": sun.source}
