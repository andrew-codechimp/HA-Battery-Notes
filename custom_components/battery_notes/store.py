"""Data store for battery_notes."""

from __future__ import annotations

import logging
import re
from collections import OrderedDict
from collections.abc import MutableMapping
from datetime import datetime
from typing import Any, cast

import attr

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import (
    DOMAIN,
    LAST_REPLACED,
    LAST_REPORTED,
)

_LOGGER = logging.getLogger(__name__)

DATA_REGISTRY = f"{DOMAIN}_storage"
STORAGE_KEY = f"{DOMAIN}.storage"
STORAGE_VERSION_MAJOR = 1
STORAGE_VERSION_MINOR = 4
SAVE_DELAY = 10
# Last reported data changes with every battery report, batch it into fewer writes
REPORTED_SAVE_DELAY = 15 * 60


@attr.s(slots=True, frozen=True)
class DeviceEntry:
    # pylint: disable=too-few-public-methods
    """Battery Notes Device storage Entry."""

    device_id = attr.ib(type=str, default=None)
    battery_last_replaced = attr.ib(type=datetime, default=None)
    battery_last_reported = attr.ib(type=datetime, default=None)
    battery_last_reported_level = attr.ib(type=float, default=None)
    previous_entity_percentage = attr.ib(type=str, default=None)
    previous_entity_low = attr.ib(type=str, default=None)


@attr.s(slots=True, frozen=True)
class EntityEntry:
    # pylint: disable=too-few-public-methods
    """Battery Notes Entity storage Entry."""

    entity_id = attr.ib(type=str, default=None)
    battery_last_replaced = attr.ib(type=datetime, default=None)
    battery_last_reported = attr.ib(type=datetime, default=None)
    battery_last_reported_level = attr.ib(type=float, default=None)
    previous_entity_percentage = attr.ib(type=str, default=None)
    previous_entity_low = attr.ib(type=str, default=None)


def _known_fields(entry_class: type, data: dict[str, Any]) -> dict[str, Any]:
    """Return the stored fields the entry class knows, ignoring unknown ones.

    Storage written by a newer version may contain fields this version doesn't have.
    """
    fields = attr.fields_dict(entry_class)
    return {key: value for key, value in data.items() if key in fields}


def _fix_datetime_string(datetime_str: str) -> str:
    """Fix datetime string by replacing colon with period before microseconds."""
    # Prior to 3.3.2 there was an issue where microseconds were formatted with a colon and are held in storage.

    # Look for timezone offset at the end (e.g., +00:00, -05:00, Z)
    tz_match = re.search(r"([+-]\d{2}:\d{2}|[+-]\d{4}|Z)$", datetime_str)

    if tz_match:
        # Split into datetime and timezone parts
        tz_start = tz_match.start()
        datetime_part = datetime_str[:tz_start]
        tz_part = datetime_str[tz_start:]
    else:
        datetime_part = datetime_str
        tz_part = "+00:00"

    # Replace colon with period only if followed by exactly 6 digits (microseconds)
    datetime_part = re.sub(r":(\d{6})$", r".\1", datetime_part)

    return datetime_part + tz_part


class MigratableStore(Store):
    """Holds battery notes data."""

    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        data: dict,
    ):
        if old_major_version == 1:
            if old_minor_version < 2:
                for device in data.get("devices", []):
                    last_replaced = device.get(LAST_REPLACED)
                    if last_replaced:
                        device[LAST_REPLACED] = _fix_datetime_string(last_replaced)

                    last_reported = device.get(LAST_REPORTED)
                    if last_reported:
                        device[LAST_REPORTED] = _fix_datetime_string(last_reported)
                for entity in data.get("entities", []):
                    last_replaced = entity.get(LAST_REPLACED)
                    if last_replaced:
                        entity[LAST_REPLACED] = _fix_datetime_string(last_replaced)

                    last_reported = entity.get(LAST_REPORTED)
                    if last_reported:
                        entity[LAST_REPORTED] = _fix_datetime_string(last_reported)
        return data


class BatteryNotesStorage:
    """Class to hold battery notes data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the storage."""
        self.hass = hass
        self.devices: MutableMapping[str, DeviceEntry] = {}
        self.entities: MutableMapping[str, EntityEntry] = {}
        self.hidden_entities: dict[str, set[str]] = {}
        self._save_due: float | None = None
        self._store = MigratableStore(
            hass,
            STORAGE_VERSION_MAJOR,
            STORAGE_KEY,
            minor_version=STORAGE_VERSION_MINOR,
        )

    async def async_load(self) -> None:
        """Load the registry of schedule entries."""
        data = await self._store.async_load()
        devices: OrderedDict[str, DeviceEntry] = OrderedDict()
        entities: OrderedDict[str, EntityEntry] = OrderedDict()

        if data is not None and "devices" in data:
            for device in data["devices"]:
                devices[device["device_id"]] = DeviceEntry(
                    **_known_fields(DeviceEntry, device)
                )

        self.devices = devices

        if data is not None and "entities" in data:
            for entity in data["entities"]:
                entities[entity["entity_id"]] = EntityEntry(
                    **_known_fields(EntityEntry, entity)
                )

        self.entities = entities
        self.hidden_entities = {
            subentry_id: set(registry_ids)
            for subentry_id, registry_ids in (data or {})
            .get("hidden_entities", {})
            .items()
        }

    @callback
    def async_set_hidden_entities(
        self, subentry_id: str, registry_ids: set[str]
    ) -> None:
        """Persist source registry IDs hidden by a note, separately from history."""
        if self.hidden_entities.get(subentry_id, set()) == registry_ids:
            return
        if registry_ids:
            self.hidden_entities[subentry_id] = registry_ids
        else:
            self.hidden_entities.pop(subentry_id, None)
        self.async_schedule_save()

    @callback
    def async_schedule_save(self, save_delay: float = SAVE_DELAY) -> None:
        """Schedule saving the registry.

        Store.async_delay_save pushes a pending write back on every call, so only
        schedule when this save is due earlier than the pending one. Frequent updates
        are then batched into a single write rather than postponing it.
        """
        save_due = self.hass.loop.time() + save_delay
        if self._save_due is not None and self._save_due <= save_due:
            return

        self._save_due = save_due
        self._store.async_delay_save(self._data_to_save, save_delay)

    async def async_save(self) -> None:
        """Save the registry."""
        await self._store.async_save(self._data_to_save())

    @callback
    def _data_to_save(self) -> dict:
        """Return data for the registry to store in a file."""
        # Called when the data is written, any later change needs a new save
        self._save_due = None

        store_data: dict[str, Any] = {}

        store_data["devices"] = [attr.asdict(entry) for entry in self.devices.values()]
        store_data["entities"] = [
            attr.asdict(entry) for entry in self.entities.values()
        ]

        store_data["hidden_entities"] = {
            subentry_id: sorted(registry_ids)
            for subentry_id, registry_ids in self.hidden_entities.items()
        }

        return store_data

    async def async_delete(self):
        """Delete data."""
        _LOGGER.warning("Removing battery notes data!")
        await self._store.async_remove()
        self.devices = {}
        self.entities = {}
        self.hidden_entities = {}

    @callback
    def async_get_device(self, device_id) -> dict[str, Any] | None:
        """Get an existing device by id."""
        res = self.devices.get(device_id)
        return attr.asdict(res) if res else None

    @callback
    def async_get_devices(self):
        """Get all existing devices."""
        res = {}
        for key, val in self.devices.items():
            res[key] = attr.asdict(val)
        return res

    @callback
    def async_create_device(
        self, device_id: str, data: dict, save_delay: float = SAVE_DELAY
    ) -> DeviceEntry | None:
        """Create a new DeviceEntry."""
        if device_id in self.devices:
            return None
        new_device = DeviceEntry(**data, device_id=device_id)
        self.devices[device_id] = new_device
        self.async_schedule_save(save_delay)
        return new_device

    @callback
    def async_delete_device(self, device_id: str) -> bool:
        """Delete DeviceEntry."""
        if device_id in self.devices:
            del self.devices[device_id]
            self.async_schedule_save()
            return True
        return False

    @callback
    def async_update_device(
        self, device_id: str, changes: dict, save_delay: float = SAVE_DELAY
    ) -> DeviceEntry:
        """Update existing DeviceEntry."""
        old = self.devices[device_id]
        new = self.devices[device_id] = attr.evolve(old, **changes)
        self.async_schedule_save(save_delay)
        return new

    @callback
    def async_change_device_id(self, old_device_id: str, new_device_id: str) -> None:
        """Change an existing DeviceEntry ID."""
        if new_device_id in self.devices:
            raise ValueError(f"Device {new_device_id} already exists")

        old = self.devices.pop(old_device_id, None)
        if old is not None:
            self.devices[new_device_id] = attr.evolve(old, device_id=new_device_id)
            self.async_schedule_save()

    @callback
    def async_get_entity(self, entity_id) -> dict[str, Any] | None:
        """Get an existing EntityEntry by id."""
        res = self.entities.get(entity_id)
        return attr.asdict(res) if res else None

    @callback
    def async_get_entities(self):
        """Get all entities."""
        res = {}
        for key, val in self.entities.items():
            res[key] = attr.asdict(val)
        return res

    @callback
    def async_create_entity(
        self, entity_id: str, data: dict, save_delay: float = SAVE_DELAY
    ) -> EntityEntry | None:
        """Create a new EntityEntry."""
        if entity_id in self.entities:
            return None
        new_entity = EntityEntry(**data, entity_id=entity_id)
        self.entities[entity_id] = new_entity
        self.async_schedule_save(save_delay)
        return new_entity

    @callback
    def async_delete_entity(self, entity_id: str) -> bool:
        """Delete EntityEntry."""
        if entity_id in self.entities:
            del self.entities[entity_id]
            self.async_schedule_save()
            return True
        return False

    @callback
    def async_update_entity(
        self, entity_id: str, changes: dict, save_delay: float = SAVE_DELAY
    ) -> EntityEntry:
        """Update existing EntityEntry."""
        old = self.entities[entity_id]
        new = self.entities[entity_id] = attr.evolve(old, **changes)
        self.async_schedule_save(save_delay)
        return new


async def async_get_registry(hass: HomeAssistant) -> BatteryNotesStorage:
    """Return battery notes storage instance."""
    task = hass.data.get(DATA_REGISTRY)

    if task is None:

        async def _load_reg() -> BatteryNotesStorage:
            registry = BatteryNotesStorage(hass)
            await registry.async_load()
            return registry

        task = hass.data[DATA_REGISTRY] = hass.async_create_task(_load_reg())

    return cast(BatteryNotesStorage, await task)
