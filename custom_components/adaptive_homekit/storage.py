# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent storage: accessory ids, iids, capability cache, Adaptive Lighting.

Stable aid/iid values are essential: if they change, the Home app treats the
accessory as a new device and loses its room, name, automations and the
Adaptive Lighting toggle. They are therefore allocated once and persisted.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from pyhap.iid_manager import IIDManager

from .const import DOMAIN, SAVE_DELAY, STORAGE_VERSION

FIRST_AID = 2  # aid 1 is the bridge itself
SECTIONS = ("aids", "iids", "adaptive_lighting", "capabilities", "brightness_suspensions")

_LOGGER = logging.getLogger(__name__)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def sanitize(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """Valid stored data and the names of the sections that had invalid entries.

    Accessory and characteristic ids are kept whenever they are valid: losing
    them would make the Home app see new devices.
    """
    data: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}
    repaired = [] if raw is None or isinstance(raw, dict) else ["file"]
    for section in SECTIONS:
        value = data.get(section)
        table = value if isinstance(value, dict) else {}
        if section == "aids":
            clean = {k: v for k, v in table.items() if _is_int(v) and v >= FIRST_AID}
        elif section == "iids":
            clean = {
                aid: {k: v for k, v in ids.items() if _is_int(v)}
                for aid, ids in table.items()
                if isinstance(ids, dict)
            }
        else:
            clean = {k: v for k, v in table.items() if isinstance(v, dict)}
        if (section in data and not isinstance(value, dict)) or clean != table:
            repaired.append(section)
        data[section] = clean
    return data, repaired


class BridgeStorage:
    """All persistent data of one bridge (config entry)."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")
        self.data: dict[str, Any] = {}

    async def async_load(self) -> None:
        """Load data from disk, keeping every valid entry of a damaged file."""
        raw = await self._store.async_load()
        self.data, repaired = sanitize(raw)
        if repaired:
            _LOGGER.warning(
                "Ignored invalid stored data (%s); valid entries were kept",
                ", ".join(repaired),
            )

    def schedule_save(self) -> None:
        """Save soon (coalesces bursts of changes)."""
        self._store.async_delay_save(lambda: self.data, SAVE_DELAY)

    async def async_save(self) -> None:
        """Save now."""
        await self._store.async_save(self.data)

    async def async_remove(self) -> None:
        """Delete the storage file."""
        await self._store.async_remove()

    # -------------------------------------------------------------- aids

    def get_or_allocate_aid(self, key: str) -> int:
        """Return a stable accessory id for ``key`` (entity registry id)."""
        aids: dict[str, int] = self.data["aids"]
        if key in aids:
            return aids[key]
        used = set(aids.values())
        aid = FIRST_AID
        while aid in used:
            aid += 1
        aids[key] = aid
        self.schedule_save()
        return aid

    def rekey_aid(self, old_key: str, new_key: str) -> None:
        """Move an aid to a new key (e.g. entity id -> registry id)."""
        aids: dict[str, int] = self.data["aids"]
        if old_key in aids and new_key not in aids:
            aids[new_key] = aids.pop(old_key)
            self.schedule_save()

    def remove_aid(self, key: str) -> None:
        """Forget an accessory."""
        aid = self.data["aids"].pop(key, None)
        if aid is not None:
            self.data["iids"].pop(str(aid), None)
            self.schedule_save()

    # -------------------------------------------------------------- iids

    def get_or_allocate_iid(self, aid: int, key: str) -> int:
        """Return a stable iid for a service/characteristic of ``aid``."""
        table: dict[str, int] = self.data["iids"].setdefault(str(aid), {})
        if key in table:
            return table[key]
        iid = max(table.values(), default=0) + 1
        table[key] = iid
        self.schedule_save()
        return iid

    # -------------------------------------------------- adaptive lighting

    def get_transition(self, entity_id: str) -> dict[str, Any] | None:
        """Persisted Adaptive Lighting transition of a light."""
        return self.data["adaptive_lighting"].get(entity_id)

    def set_transition(self, entity_id: str, transition: dict[str, Any] | None) -> None:
        """Persist (or clear) the Adaptive Lighting transition of a light."""
        table = self.data["adaptive_lighting"]
        if transition is None:
            if table.pop(entity_id, None) is None:
                return
        else:
            table[entity_id] = transition
        self.schedule_save()

    # -------------------------------------------------------- capabilities

    def get_capabilities(self, entity_id: str) -> dict[str, Any] | None:
        """Cached capabilities (used while a light is not loaded yet)."""
        return self.data["capabilities"].get(entity_id)

    def set_capabilities(self, entity_id: str, caps: dict[str, Any]) -> None:
        """Cache capabilities."""
        if self.data["capabilities"].get(entity_id) != caps:
            self.data["capabilities"][entity_id] = caps
            self.schedule_save()

    # --------------------------------------------- adaptive brightness

    def get_brightness_suspension(self, entity_id: str) -> dict[str, Any] | None:
        """Persisted manual-override suspension of a light."""
        return self.data["brightness_suspensions"].get(entity_id)

    def set_brightness_suspension(self, entity_id: str, data: dict[str, Any] | None) -> None:
        """Persist (or clear) the suspension of a light."""
        table = self.data["brightness_suspensions"]
        if data is None:
            if table.pop(entity_id, None) is None:
                return
        else:
            table[entity_id] = data
        self.schedule_save()


class PersistentIIDManager(IIDManager):
    """IID manager that keeps iids stable across restarts and changes.

    The key is built from the service type (+ subtype) and the characteristic
    type, so adding or removing a characteristic never renumbers the others.
    """

    def __init__(self, storage: BridgeStorage, aid: int) -> None:
        super().__init__()
        self._storage = storage
        self._aid = aid

    def get_iid_for_obj(self, obj: Any) -> int:
        """Allocate the iid for a service or characteristic."""
        from pyhap.characteristic import Characteristic  # noqa: PLC0415

        if isinstance(obj, Characteristic):
            service = obj.service
            key = f"{service.type_id}|{service.unique_id or ''}|{obj.type_id}"
        else:
            key = f"{obj.type_id}|{obj.unique_id or ''}"
        iid = self._storage.get_or_allocate_iid(self._aid, key)
        if iid in self.objs:
            raise RuntimeError(f"IID {iid} already in use on accessory {self._aid}")
        return iid
