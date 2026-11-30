# SPDX-License-Identifier: GPL-3.0-or-later
"""The HomeKit bridge: HAP server, accessories and Home Assistant wiring."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from datetime import datetime, timedelta
import logging
import math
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
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_call_later,
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_time_interval,
)
from pyhap import util as pyhap_util
from pyhap.accessory import Bridge
from pyhap.accessory_driver import AccessoryDriver
from pyhap.loader import get_loader

from .accessory import LightAccessory
from .brightness_profiles import (
    AUTOMATIONS_IGNORE,
    C_ENABLED,
    C_LIGHTS,
    E_AUTOMATIONS,
    E_FULL_ELEVATION,
    E_INTERVAL,
    E_SUN_SOURCE,
    F_AREA,
    Conditions,
    EffectiveProfile,
    engine_settings,
    resolve_profile,
)
from .capabilities import LightCapabilities, apply_settings, detect_capabilities
from .const import (
    CONF_ADVERTISE_IP,
    CONF_BRIDGE_ENABLED,
    CONF_BRIDGE_NAME,
    CONF_DETECT_EXTERNAL_CHANGES,
    CONF_ENTITIES,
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
    SIGNAL_TICK,
    SUMMARY_REFRESH_DELAY,
)
from .device_library import get_library
from .helpers import homekit_safe_name, referenced_entities
from .interventions import (
    BRIGHTNESS_SERVICE_KEYS,
    COLOR_SERVICE_KEYS,
    from_service_call,
)
from .options import brightness_config, homekit_light_settings
from .presence import vacancy_ends_at
from .storage import BridgeStorage, PersistentIIDManager
from .sun_provider import SunProvider

_LOGGER = logging.getLogger(__name__)

BRIDGE_AID = 1
RESTORE_STAGGER_SECONDS = 0.5
# Adaptive Brightness commands of different lights are spread over time: one
# every 0.25 s for a few lights; for many, small batches every 0.25 s so that a
# whole queue is served within 8 s (at most 5 a slot: 20 commands a second per
# bridge, a pace Hue, Zigbee and cloud integrations absorb).
BRIGHTNESS_SLOT = 0.25
BRIGHTNESS_DISPATCH_WINDOW = 8.0
BRIGHTNESS_MAX_BATCH = 5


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


class SilentBridge(Bridge):
    """HAP-python bridge that does not print the setup code to the console.

    HAP-python prints the setup code and QR payload on stdout when unpaired,
    which ends up in container logs. The code is shown in a Home Assistant
    notification instead (like Home Assistant's own HomeKit integration).
    """

    def setup_message(self) -> None:
        """Do not print the setup code."""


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
        # Lights waiting for their Adaptive Brightness update (FIFO, each once)
        # and the single timer that serves them.
        self._brightness_queue: dict[str, None] = {}
        self._brightness_drain_unsub: CALLBACK_TYPE | None = None
        self._brightness_batch = 1
        # Presence sensors of the lights' rooms (sensor → lights), and their timers.
        self._presence_users: dict[str, list[str]] = {}
        self._presence_unsub: CALLBACK_TYPE | None = None
        self._vacancy_timers: dict[str, CALLBACK_TYPE] = {}
        self._presence_dirty = False
        self.options_snapshot: dict[str, Any] = dict(entry.options)
        # Caches, cleared when the configuration or the registries change.
        self._cache_config: Any = None
        self._brightness_config: dict[str, Any] = {}
        self._profiles: dict[str, EffectiveProfile] = {}
        self._areas: dict[str, tuple[str | None, str]] = {}
        self._summary_unsub: CALLBACK_TYPE | None = None
        self._config_changed_unsub: CALLBACK_TYPE | None = None
        # Why the HomeKit server could not start (port in use…), for the UI.
        self.start_error: str | None = None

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
        """HomeKit / Adaptive Lighting settings of a light."""
        return homekit_light_settings(self.options, entity_id)

    # --------------------------------------------------- adaptive brightness

    @property
    def brightness_config(self) -> dict[str, Any]:
        """Adaptive Brightness configuration (profiles, master switch)."""
        self._valid_cache()
        return self._brightness_config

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
        options = self.entry.options
        if options is not self._cache_config:
            self._cache_config = options
            self._brightness_config = brightness_config(options)
            self._profiles.clear()
            self._areas.clear()
            self._presence_dirty = True

    @callback
    def invalidate_caches(self, _event: Any = None) -> None:
        """Options or registries changed: recompute rooms and profiles."""
        self._cache_config = None
        self._profiles.clear()
        self._areas.clear()
        self._presence_dirty = True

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
        """Capabilities of a light: its accessory, otherwise detected / cached."""
        if (accessory := self.accessories.get(entity_id)) is not None:
            return accessory.caps
        return self._detect_capabilities(entity_id, store=False)

    def _detect_capabilities(self, entity_id: str, store: bool) -> LightCapabilities | None:
        """Current state > stored capabilities > on/off light (None: unknown entity).

        A light that is not loaded yet keeps its stored capabilities, so the
        Home app keeps its accessory (room, name, automations).
        """
        settings = self.light_settings(entity_id)
        state = self.hass.states.get(entity_id)
        if state is None or not state.attributes.get("supported_color_modes"):
            if (cached := self.storage.get_capabilities(entity_id)) is not None:
                try:
                    caps = LightCapabilities.from_dict(cached)
                except KeyError, TypeError, ValueError:
                    _LOGGER.warning("%s: ignoring invalid stored capabilities", entity_id)
                else:
                    apply_settings(caps, settings)
                    return caps
            if state is None:
                return None
        caps = detect_capabilities(state, settings)
        if store:
            self.storage.set_capabilities(entity_id, caps.as_dict())
        return caps

    def exposed_rooms(self) -> list[str]:
        """Areas that contain at least one exposed light."""
        rooms = {self.light_area(e)[0] for e in self.entity_ids}
        return sorted(r for r in rooms if r)

    def room_lights(self, area_id: str) -> list[str]:
        """Exposed lights of a room."""
        return [e for e in self.entity_ids if self.light_area(e)[0] == area_id]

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
            self._async_stop_presence()
            return
        interval = max(10, int(self.brightness_engine[E_INTERVAL]))
        self._brightness_tick_unsub = async_track_time_interval(
            self.hass, self._async_brightness_tick, timedelta(seconds=interval)
        )
        self._async_track_presence()

    @callback
    def _async_brightness_tick(self, _now: Any = None) -> None:
        """Queue the lights whose brightness must follow the curve.

        A cycle never cancels the previous one: a light still waiting keeps its
        place and is not queued twice, so with any number of lights and any
        interval every light is served, in order (no starvation).
        """
        if self._presence_dirty:
            self._async_track_presence()
        self._async_queue_brightness(list(self.accessories))
        async_dispatcher_send(self.hass, SIGNAL_TICK.format(self.entry_id))

    @callback
    def _async_queue_brightness(self, entity_ids: list[str]) -> None:
        """Queue the given lights that are away from their target, and serve the queue."""
        for entity_id in entity_ids:
            accessory = self.accessories.get(entity_id)
            controller = accessory.brightness if accessory is not None else None
            if controller is not None and controller.needs_update():
                self._brightness_queue.setdefault(entity_id, None)
        if self._brightness_queue and self._brightness_drain_unsub is None:
            slots = BRIGHTNESS_DISPATCH_WINDOW / BRIGHTNESS_SLOT
            self._brightness_batch = min(
                BRIGHTNESS_MAX_BATCH, max(1, math.ceil(len(self._brightness_queue) / slots))
            )
            self._async_drain_brightness()

    # ---------------------------------------------------------------- presence

    @callback
    def _async_track_presence(self) -> None:
        """Follow the presence sensors of the lights' rooms (re-done when profiles change)."""
        self._async_stop_presence()
        self._presence_dirty = False
        if not self.running or not self.brightness_enabled:
            return
        users: dict[str, list[str]] = {}
        for entity_id in self.accessories:
            if sensor := self.brightness_profile(entity_id).presence_sensor:
                users.setdefault(sensor, []).append(entity_id)
        self._presence_users = users
        if not users:
            return
        self._presence_unsub = async_track_state_change_event(
            self.hass, list(users), self._async_presence_changed
        )
        for sensor in users:
            self._async_schedule_vacancy(sensor)

    @callback
    def _async_stop_presence(self) -> None:
        if self._presence_unsub is not None:
            self._presence_unsub()
            self._presence_unsub = None
        for unsub in self._vacancy_timers.values():
            unsub()
        self._vacancy_timers.clear()
        self._presence_users = {}

    @callback
    def _async_presence_changed(self, event: Event[EventStateChangedData]) -> None:
        """Someone came back (served at once), or the room emptied (timer for the delay)."""
        sensor = event.data["entity_id"]
        self._async_schedule_vacancy(sensor)
        self._async_queue_brightness(self._presence_users.get(sensor, []))

    @callback
    def _async_schedule_vacancy(self, sensor: str) -> None:
        """Serve the sensor's lights when its room becomes empty."""
        if (unsub := self._vacancy_timers.pop(sensor, None)) is not None:
            unsub()
        lights = self._presence_users.get(sensor, [])
        if not lights:
            return
        delay = min(self.brightness_profile(entity_id).vacancy_delay for entity_id in lights)
        ends = vacancy_ends_at(self.hass, sensor, delay)
        if ends is None:
            return

        @callback
        def _empty(_now: Any) -> None:
            self._vacancy_timers.pop(sensor, None)
            self._async_queue_brightness(lights)

        self._vacancy_timers[sensor] = async_track_point_in_utc_time(
            self.hass, _empty, ends + timedelta(seconds=1)
        )

    @callback
    def _async_drain_brightness(self, _now: Any = None) -> None:
        """Serve the next lights of the queue (one batch), then wait a slot."""
        self._brightness_drain_unsub = None
        sent = 0
        while self._brightness_queue and sent < self._brightness_batch:
            entity_id = next(iter(self._brightness_queue))
            del self._brightness_queue[entity_id]
            accessory = self.accessories.get(entity_id)
            if accessory is None or accessory.brightness is None:
                continue
            # The target is computed now, not when the light was queued.
            if accessory.brightness.async_continuous_update():
                sent += 1
        if self._brightness_queue:
            self._brightness_drain_unsub = async_call_later(
                self.hass, BRIGHTNESS_SLOT, self._async_drain_brightness
            )

    @callback
    def _async_cancel_brightness_queue(self) -> None:
        self._brightness_queue.clear()
        if self._brightness_drain_unsub is not None:
            self._brightness_drain_unsub()
            self._brightness_drain_unsub = None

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
        bus = self.hass.bus
        listen = self.entry.async_on_unload
        listen(bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self.invalidate_caches))
        listen(bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self.invalidate_caches))
        if not self.enabled:
            _LOGGER.info("%s is disabled in the options", self.name)
            return
        if self.hass.state is CoreState.running:
            try:
                await self.async_start()
            except OSError as err:
                # Home Assistant retries the setup with a growing delay.
                raise ConfigEntryNotReady(
                    f"HomeKit server cannot start on port {self.port}: {err}"
                ) from err
        else:

            async def _start(_event: Event) -> None:
                self._started_listener = None
                try:
                    await self.async_start()
                except OSError:
                    # Reloaded: the setup then retries as above.
                    self.hass.config_entries.async_schedule_reload(self.entry_id)

            self._started_listener = self.hass.bus.async_listen_once(
                EVENT_HOMEASSISTANT_STARTED, _start
            )

    async def async_start(self) -> None:
        """Create the HAP driver and accessories, then start serving.

        If the server cannot start (port in use…), nothing is left behind:
        no listener, no accessory, no timer.
        """
        if self.running:
            return
        try:
            await self._async_start()
        except OSError as err:
            self.start_error = str(err)
            # Not an error log: Home Assistant reports the retry itself.
            _LOGGER.debug("%s cannot start on port %s: %s", self.name, self.port, err)
            for unsub in self._unsubs:
                unsub()
            self._unsubs.clear()
            for accessory in self.accessories.values():
                accessory.async_shutdown()
            self.accessories.clear()
            self.driver = self.bridge = None
            self.async_refresh_all()
            raise
        self.start_error = None
        self.async_pairing_changed()

    async def _async_start(self) -> None:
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

        self.bridge = SilentBridge(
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

    async def _async_hass_stop(self, _event: Event) -> None:
        """Home Assistant shuts down: unregister from mDNS cleanly."""
        self._stop_listener = None
        await self.async_stop()

    async def async_stop(self) -> None:
        """Stop the HAP server and all timers."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._async_cancel_brightness_queue()
        self._async_stop_presence()
        for name in (
            "_started_listener",
            "_stop_listener",
            "_brightness_tick_unsub",
            "_summary_unsub",
            "_config_changed_unsub",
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
        caps = self._detect_capabilities(entity_id, store=True)
        if caps is None:
            _LOGGER.warning("%s does not exist yet; it will be added once it does", entity_id)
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
        self._presence_dirty = True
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
        self._async_config_changed()
        if accessory is not None:
            accessory.async_start()
        self.async_refresh_all()

    @callback
    def _async_config_changed(self) -> None:
        """Tell HomeKit that the accessories changed, once for a burst of changes.

        ``driver.config_changed()`` would write the pairing file in the event
        loop, once per accessory: here the version is bumped once a second at
        most and the file is written in the executor.
        """
        if self._config_changed_unsub is not None:
            return

        @callback
        def _apply(_now: Any) -> None:
            self._config_changed_unsub = None
            if self.driver is None or not self.running:
                return
            self.driver.state.increment_config_version()
            self.driver.async_persist()
            self.driver.async_update_advertisement()

        self._config_changed_unsub = async_call_later(self.hass, 1.0, _apply)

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
        if not (COLOR_SERVICE_KEYS | BRIGHTNESS_SERVICE_KEYS).intersection(service_data):
            return
        try:
            targets = referenced_entities(self.hass, dict(service_data))
        except (HomeAssistantError, KeyError, TypeError, ValueError) as err:
            _LOGGER.debug("Could not resolve the targets of %s: %s", service_data, err)
            return
        keep_control = self.brightness_engine[E_AUTOMATIONS] == AUTOMATIONS_IGNORE
        for entity_id in targets & self.accessories.keys():
            accessory = self.accessories[entity_id]
            accessory.apply_manual_changes(
                from_service_call(service_data, event.context, accessory.commands, keep_control)
            )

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
            _LOGGER.debug("%s is not paired yet", self.name)  # never log the setup code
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
