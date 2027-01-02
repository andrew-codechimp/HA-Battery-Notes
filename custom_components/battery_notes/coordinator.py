"""DataUpdateCoordinator for battery notes."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
)
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN, SensorDeviceClass
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import (
    CONF_DEVICE_ID,
    PERCENTAGE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    EntityStateAttribute,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.entity_registry import RegistryEntry
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .common import missing_device_issue_id, validate_is_float
from .const import (
    ATTR_AREA_NAME,
    ATTR_BATTERY_INCREASE_THRESHOLD,
    ATTR_BATTERY_LAST_REPLACED,
    ATTR_BATTERY_LEVEL,
    ATTR_BATTERY_LOW,
    ATTR_BATTERY_LOW_THRESHOLD,
    ATTR_BATTERY_QUANTITY,
    ATTR_BATTERY_THRESHOLD_REMINDER,
    ATTR_BATTERY_TYPE,
    ATTR_BATTERY_TYPE_AND_QUANTITY,
    ATTR_DEVICE_ID,
    ATTR_DEVICE_NAME,
    ATTR_NOTE,
    ATTR_PREVIOUS_BATTERY_LEVEL,
    ATTR_REMOVE,
    ATTR_SOURCE_ENTITY_ID,
    CONF_ADVANCED_SETTINGS,
    CONF_BATTERY_INCREASE_THRESHOLD,
    CONF_BATTERY_LOW_TEMPLATE,
    CONF_BATTERY_LOW_THRESHOLD,
    CONF_BATTERY_PERCENTAGE_TEMPLATE,
    CONF_BATTERY_QUANTITY,
    CONF_BATTERY_TYPE,
    CONF_FILTER_OUTLIERS,
    CONF_NOTE,
    CONF_RETAIN_STATE,
    CONF_SOURCE_ENTITY_ID,
    DEFAULT_BATTERY_INCREASE_THRESHOLD,
    DEFAULT_BATTERY_LOW_THRESHOLD,
    DOMAIN,
    EVENT_BATTERY_INCREASED,
    EVENT_BATTERY_REPLACED,
    EVENT_BATTERY_THRESHOLD,
    LAST_REPLACED,
    LAST_REPORTED,
    LAST_REPORTED_LEVEL,
    PREVIOUS_ENTITY_LOW,
    PREVIOUS_ENTITY_PERCENTAGE,
)
from .filters import LowOutlierFilter
from .store import REPORTED_SAVE_DELAY, SAVE_DELAY, BatteryNotesStorage

_LOGGER = logging.getLogger(__name__)


def _ensure_utc(dt_val: datetime) -> datetime:
    """Ensure a datetime is timezone-aware (UTC). Fixes naive datetimes from old storage."""
    if dt_val.tzinfo is None:
        return dt_val.replace(tzinfo=UTC)
    return dt_val


@dataclass
class BatteryNotesDomainConfig:
    """Class for sharing config data within the BatteryNotes integration."""

    enable_autodiscovery: bool = True
    show_all_devices: bool = False
    enable_replaced: bool = True
    hide_battery: bool = False
    hide_battery_low: bool = False
    round_battery: bool = False
    default_battery_increased_threshold: int = DEFAULT_BATTERY_INCREASE_THRESHOLD
    default_battery_low_threshold: int = DEFAULT_BATTERY_LOW_THRESHOLD
    auto_replace_battery: bool = False
    library_last_update: datetime | None = None
    skip_library_download: bool = False
    user_library: str = ""
    store: BatteryNotesStorage | None = None


MY_KEY: HassKey[BatteryNotesDomainConfig] = HassKey(DOMAIN)

type BatteryNotesConfigEntry = ConfigEntry[BatteryNotesData]


@dataclass
class BatteryNotesData:
    """Class for sharing data within the BatteryNotes integration."""

    domain_config: BatteryNotesDomainConfig
    store: BatteryNotesStorage
    loaded_subentries: dict[str, ConfigSubentry]
    subentry_coordinators: dict[str, BatteryNotesSubentryCoordinator] | None = None


class BatteryNotesSubentryCoordinator(DataUpdateCoordinator[None]):
    """Define an object to hold Battery Notes device."""

    config_entry: BatteryNotesConfigEntry
    device_id: str | None = None
    source_entity_id: str | None = None
    device_name: str
    battery_type: str
    battery_quantity: int
    battery_note: str
    battery_increased_threshold: int
    battery_low_threshold: int
    battery_low_template: str | None
    battery_percentage_template: str | None
    retain_state: bool = False
    wrapped_battery: RegistryEntry | None = None
    wrapped_battery_low: RegistryEntry | None = None
    is_orphaned: bool = False
    last_wrapped_battery_state_write: datetime | None = None
    _current_battery_level: str | None = None
    _previous_battery_low: bool | None = None
    _previous_battery_level: str | None = None
    _battery_low_template_state: bool = False
    _previous_battery_low_template_state: bool | None = None
    _battery_low_binary_state: bool = False
    _previous_battery_low_binary_state: bool | None = None
    _outlier_filter: LowOutlierFilter | None = None
    _link_retry_delay: timedelta = timedelta(minutes=2)

    def __init__(  # noqa: PLR0912
        self,
        hass: HomeAssistant,
        config_entry: BatteryNotesConfigEntry,
        subentry: ConfigSubentry,
    ):
        """Initialize."""
        super().__init__(hass, _LOGGER, config_entry=config_entry, name=DOMAIN)

        self.reset_jobs: list[CALLBACK_TYPE] = []

        self.config_entry = config_entry
        self.subentry = subentry

        self.device_id = self.subentry.data.get(CONF_DEVICE_ID, None)
        self.source_entity_id = self.subentry.data.get(CONF_SOURCE_ENTITY_ID, None)

        # Read the note's configuration before linking to the source, so orphaned
        # notes are fully initialised too
        self.device_name = self.subentry.title
        self.battery_type = cast(str, self.subentry.data.get(CONF_BATTERY_TYPE, ""))
        self.battery_note = cast(str, self.subentry.data.get(CONF_NOTE, ""))
        try:
            self.battery_quantity = int(
                self.subentry.data.get(CONF_BATTERY_QUANTITY, 1)
            )
        except (TypeError, ValueError):
            self.battery_quantity = 1

        self.battery_increased_threshold = int(
            self.subentry.data.get(CONF_BATTERY_INCREASE_THRESHOLD, 0)
        )

        self.battery_low_threshold = int(
            self.subentry.data.get(CONF_BATTERY_LOW_THRESHOLD, 0)
        )

        if self.battery_low_threshold == 0:
            self.battery_low_threshold = self.config_entry.runtime_data.domain_config.default_battery_low_threshold
        if self.battery_increased_threshold == 0:
            self.battery_increased_threshold = self.config_entry.runtime_data.domain_config.default_battery_increased_threshold

        self.battery_low_template = self.subentry.data[CONF_ADVANCED_SETTINGS].get(
            CONF_BATTERY_LOW_TEMPLATE, None
        )

        self.battery_percentage_template = self.subentry.data[
            CONF_ADVANCED_SETTINGS
        ].get(CONF_BATTERY_PERCENTAGE_TEMPLATE, None)

        if self.subentry.data[CONF_ADVANCED_SETTINGS].get(CONF_FILTER_OUTLIERS, False):
            self._outlier_filter = LowOutlierFilter(window_size=3, radius=80)
            _LOGGER.debug("Outlier filter enabled")

        self.retain_state = self.subentry.data[CONF_ADVANCED_SETTINGS].get(
            CONF_RETAIN_STATE, False
        )

        if not self._link_to_source():
            self.is_orphaned = True
            self._schedule_link_retry()
            return

        if self.wrapped_battery:
            _LOGGER.debug(
                "%s low threshold set at %d",
                self.wrapped_battery.entity_id,
                self.battery_low_threshold,
            )

        # If there is not a last replaced, set to device created date if not epoch
        device_registry = dr.async_get(self.hass)
        entity_registry = er.async_get(self.hass)
        if not self.last_replaced:
            last_replaced = None
            if self.device_id:
                device_entry = device_registry.async_get(self.device_id)

                if device_entry and device_entry.created_at.year > 1970:
                    last_replaced = device_entry.created_at
            elif self.source_entity_id:
                entity = entity_registry.async_get(self.source_entity_id)
                if entity and entity.created_at.year > 1970:
                    last_replaced = entity.created_at

            _LOGGER.debug(
                "Defaulting %s battery last replaced to %s",
                self.source_entity_id or self.device_id,
                last_replaced,
            )

            if last_replaced:
                self.last_replaced = last_replaced

        # If there is not a last_reported set to now
        if not self.last_reported:
            last_reported = dt_util.utcnow()
            _LOGGER.debug(
                "Defaulting %s battery last reported to %s",
                self.source_entity_id or self.device_id,
                last_reported,
            )
            self.last_reported = last_reported

    def _schedule_link_retry(self) -> None:
        """Keep the repair while waiting to retry the source link."""
        ir.async_keep_issue(
            self.hass, DOMAIN, missing_device_issue_id(self.subentry.subentry_id)
        )

        @callback
        def _retry_link_to_source(_now: datetime) -> None:
            if self.subentry.subentry_id not in self.config_entry.subentries:
                return
            if not self._link_to_source():
                self._async_create_missing_device_issue()
                return

            self.is_orphaned = False
            _LOGGER.debug(
                "%s source link restored; reloading entry to create entities",
                self.subentry.subentry_id,
            )
            self.hass.async_create_task(
                self.hass.config_entries.async_reload(self.config_entry.entry_id)
            )

        remove_retry = async_call_later(
            self.hass,
            self._link_retry_delay,
            _retry_link_to_source,
        )
        self.config_entry.async_on_unload(remove_retry)

    @callback
    def _async_create_missing_device_issue(self) -> None:
        """Create a repair for a source still missing after the link retry."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            missing_device_issue_id(self.subentry.subentry_id),
            config_entry_id=self.config_entry.entry_id,
            config_subentry_id=self.subentry.subentry_id,
            data={
                "entry_id": self.config_entry.entry_id,
                "subentry_id": self.subentry.subentry_id,
                "device_id": self.device_id,
                "source_entity_id": self.source_entity_id,
            },
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key="missing_device",
            translation_placeholders={"name": self.subentry.title},
        )

    def _link_to_source(self) -> bool:
        """Link the note to its configured source."""
        linked = (
            self._link_to_source_by_entity()
            if self.source_entity_id
            else self._link_to_source_by_device()
        )
        if not linked:
            return False

        self._store_wrapped_entities()
        self._check_wrapped_entities_and_fallback()
        return True

    def _link_to_source_by_entity(self) -> bool:
        """Get the source entity, determine name and associate our wrapped battery if available."""
        entity_registry = er.async_get(self.hass)
        if self.source_entity_id:
            entity = entity_registry.async_get(self.source_entity_id)

            if not entity:
                _LOGGER.warning(
                    "%s is orphaned, unable to find entity %s",
                    self.subentry.subentry_id,
                    self.source_entity_id,
                )
                return False

            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                missing_device_issue_id(self.subentry.subentry_id),
                defer_to_refresh=True,
            )

            self.device_id = entity.device_id
            device_class = entity.device_class or entity.original_device_class
            unit_of_measurement = self._source_unit_of_measurement(entity)
            # Sensor and binary sensor battery device classes share the same value
            if (
                entity.domain == SENSOR_DOMAIN
                and device_class == SensorDeviceClass.BATTERY
                and unit_of_measurement == PERCENTAGE
            ):
                self.wrapped_battery = entity
            elif (
                entity.domain == BINARY_SENSOR_DOMAIN
                and device_class == BinarySensorDeviceClass.BATTERY
            ):
                self.wrapped_battery_low = entity
            else:
                _LOGGER.debug(
                    "%s is not a battery entity device_class: %s unit_of_measurement: %s",
                    self.source_entity_id,
                    device_class,
                    unit_of_measurement,
                )

            self.device_name = self.subentry.title
        return True

    def _link_to_source_by_device(self) -> bool:
        """Get the source device determine name and associate our wrapped battery if available."""
        device_registry = dr.async_get(self.hass)
        entity_registry = er.async_get(self.hass)

        if self.device_id is not None:
            device_entities: list[RegistryEntry] = (
                entity_registry.entities.get_entries_for_device_id(
                    self.device_id, include_disabled_entities=False
                )
            )

            candidates = (
                entity
                for entity in device_entities
                if entity.domain in [SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN]
                and entity.platform
                and entity.platform != DOMAIN
            )

            # Sort entities to prioritize SENSOR_DOMAIN before BINARY_SENSOR_DOMAIN
            sorted_entities = sorted(
                candidates,
                key=lambda e: (e.domain != SENSOR_DOMAIN, e.entity_id),
            )

            for entity in sorted_entities:
                device_class = entity.device_class or entity.original_device_class

                if entity.domain == SENSOR_DOMAIN:
                    if device_class != SensorDeviceClass.BATTERY:
                        continue
                    if self._source_unit_of_measurement(entity) != PERCENTAGE:
                        continue
                    self.wrapped_battery = entity_registry.async_get(entity.entity_id)
                    break

                if entity.domain == BINARY_SENSOR_DOMAIN:
                    if device_class != BinarySensorDeviceClass.BATTERY:
                        continue
                    self.wrapped_battery_low = entity_registry.async_get(
                        entity.entity_id
                    )
                    if self.wrapped_battery:
                        break

        device_entry = None
        if self.device_id:
            device_entry = device_registry.async_get(self.device_id)
        if device_entry:
            self.device_name = (
                self.subentry.title
                if self.subentry
                else device_entry.name_by_user or device_entry.name or ""
            )
            ir.async_delete_issue(
                self.hass,
                DOMAIN,
                missing_device_issue_id(self.subentry.subentry_id),
                defer_to_refresh=True,
            )
        else:
            self.device_name = self.subentry.title

            _LOGGER.warning(
                "%s is orphaned, unable to find device %s",
                self.subentry.subentry_id,
                self.device_id,
            )
            return False

        return True

    def _source_unit_of_measurement(self, entity: RegistryEntry) -> str | None:
        """Use live units when a sleeping device has not registered them yet."""
        if entity.unit_of_measurement is not None:
            return entity.unit_of_measurement
        if state := self.hass.states.get(entity.entity_id):
            return state.attributes.get(EntityStateAttribute.UNIT_OF_MEASUREMENT)
        return None

    def _auto_replace_battery(self, *, notify_listeners: bool = False) -> None:
        """Record and raise events for an automatic battery replacement when enabled."""
        if not self.config_entry.runtime_data.domain_config.auto_replace_battery:
            return

        self.last_replaced = dt_util.utcnow()
        if notify_listeners:
            self.async_set_updated_data(None)

        self.hass.bus.async_fire(EVENT_BATTERY_REPLACED, self.event_data())

        _LOGGER.debug(
            "Entity/Device %s battery replaced on %s",
            self.source_entity_id or self.device_id,
            str(self.last_replaced),
        )

    def _store_wrapped_entities(self) -> None:
        """Store the current wrapped battery entities for future fallback."""
        if self.wrapped_battery or self.wrapped_battery_low:
            store_entry_update: dict = {}
            if self.wrapped_battery:
                previous_entity_percentage = self.wrapped_battery.entity_id
                store_entry_update.update(
                    {PREVIOUS_ENTITY_PERCENTAGE: previous_entity_percentage}
                )

            if self.wrapped_battery_low:
                previous_entity_low = self.wrapped_battery_low.entity_id
                store_entry_update.update({PREVIOUS_ENTITY_LOW: previous_entity_low})

            if self.source_entity_id:
                self.async_update_entity_config(
                    entity_id=self.source_entity_id, data=store_entry_update
                )
            elif self.device_id:
                self.async_update_device_config(
                    device_id=self.device_id, data=store_entry_update
                )

    def _check_wrapped_entities_and_fallback(self) -> None:
        """Check current wrapped entities and use fallback entities if the current ones are not available."""
        if self.wrapped_battery and self.wrapped_battery_low:
            return

        store_entry = None
        if self.source_entity_id:
            store_entry = self.config_entry.runtime_data.store.async_get_entity(
                self.source_entity_id
            )
        elif self.device_id:
            store_entry = self.config_entry.runtime_data.store.async_get_device(
                self.device_id
            )

        if not store_entry:
            return

        entity_registry = er.async_get(self.hass)
        if not self.wrapped_battery:
            previous_entity_id_percentage = store_entry.get(
                PREVIOUS_ENTITY_PERCENTAGE, None
            )
            if previous_entity_id_percentage:
                percentage_entity = entity_registry.async_get(
                    previous_entity_id_percentage
                )
                if percentage_entity and (
                    self.device_id is None
                    or percentage_entity.device_id == self.device_id
                ):
                    self.wrapped_battery = percentage_entity

                    _LOGGER.debug(
                        "Falling back to previous entity for battery percentage: %s",
                        previous_entity_id_percentage,
                    )
        if not self.wrapped_battery_low:
            previous_entity_id_low = store_entry.get(PREVIOUS_ENTITY_LOW, None)
            if previous_entity_id_low:
                low_entity = entity_registry.async_get(previous_entity_id_low)
                if low_entity and (
                    self.device_id is None or low_entity.device_id == self.device_id
                ):
                    self.wrapped_battery_low = low_entity
                    _LOGGER.debug(
                        "Falling back to previous entity for battery low: %s",
                        previous_entity_id_low,
                    )

    @property
    def unique_id(self) -> str:
        """Return a unique ID for the coordinator."""
        return f"{self.config_entry.entry_id}_{self.subentry.subentry_id}"

    @property
    def source_entity_name(self) -> str:
        """Return the source entity's own name without its device prefix."""
        if not self.source_entity_id or not (
            entry := er.async_get(self.hass).async_get(self.source_entity_id)
        ):
            return ""
        if entry.name is not None:
            return entry.name
        if entry.original_name_unprefixed is not None:
            return entry.original_name_unprefixed
        return entry.original_name or ""

    @property
    def area_name(self):
        """Get the area name of the source_entity_id or device_id."""
        device_id = self.device_id
        area_id = None
        if self.source_entity_id:
            registry_entry = er.async_get(self.hass).async_get(self.source_entity_id)
            if registry_entry is None:
                return None
            # An entity only has its own area when it overrides its device's area
            area_id = registry_entry.area_id
            device_id = registry_entry.device_id

        if area_id is None and device_id:
            device_entry = dr.async_get(self.hass).async_get(device_id)
            area_id = device_entry.area_id if device_entry else None

        if area_id and (area_entry := ar.async_get(self.hass).async_get_area(area_id)):
            return area_entry.name
        return None

    @property
    def battery_low_template_state(self):
        """Get the current battery low status from a templated device."""
        return self._battery_low_template_state

    @battery_low_template_state.setter
    def battery_low_template_state(self, value):
        """Set the current battery low status from a templated device and fire events if valid."""
        self._battery_low_template_state = value
        if (
            self._previous_battery_low_template_state is not None
            and self.battery_low_template
            and value is not None
            and value != self._previous_battery_low_template_state
        ):
            self.hass.bus.async_fire(
                EVENT_BATTERY_THRESHOLD,
                self.battery_level_event_data(
                    *self._binary_event_levels(value), reminder=False
                ),
            )

            _LOGGER.debug(
                "battery_threshold event fired Low: %s via battery_low_template setter",
                self.battery_low,
            )

            if (
                self._previous_battery_low_template_state
                and not self._battery_low_template_state
                and value
                not in [
                    STATE_UNAVAILABLE,
                    STATE_UNKNOWN,
                ]
            ):
                self._auto_replace_battery(notify_listeners=True)
                self.hass.bus.async_fire(
                    EVENT_BATTERY_INCREASED,
                    self.battery_level_event_data(100, 0),
                )

                _LOGGER.debug("battery_increased event fired via template")

        if value is not None:
            self._previous_battery_low_template_state = value

    @property
    def battery_low_binary_state(self):
        """Get the current battery low status from a binary sensor."""
        return self._battery_low_binary_state

    @battery_low_binary_state.setter
    def battery_low_binary_state(self, value):
        """Set the current battery low status from a binary sensor and fire events if valid."""
        self._battery_low_binary_state = value
        if (
            self._previous_battery_low_binary_state is not None
            and value is not None
            and value != self._previous_battery_low_binary_state
        ):
            self.hass.bus.async_fire(
                EVENT_BATTERY_THRESHOLD,
                self.battery_level_event_data(
                    *self._binary_event_levels(value), reminder=False
                ),
            )

            _LOGGER.debug(
                "battery_threshold event fired Low: %s via battery_low_binary_state setter",
                self.battery_low,
            )

            if (
                self._previous_battery_low_binary_state
                and not self._battery_low_binary_state
                and value
                not in [
                    STATE_UNAVAILABLE,
                    STATE_UNKNOWN,
                ]
            ):
                self._auto_replace_battery()
                self.hass.bus.async_fire(
                    EVENT_BATTERY_INCREASED,
                    self.battery_level_event_data(100, 0),
                )

                _LOGGER.debug("battery_increased event fired via binary sensor")

        if value is not None:
            self._previous_battery_low_binary_state = value

    @property
    def current_battery_level(self):
        """Get the current battery level."""
        return self._current_battery_level

    @current_battery_level.setter
    def current_battery_level(self, value):
        """Set the current battery level and fire events if valid."""

        is_valid_level = validate_is_float(value)

        if self._outlier_filter and is_valid_level:
            filtered_value = self._outlier_filter.filter_state(float(value))

            _LOGGER.debug(
                "Checking outlier (%s=%s) -> %s",
                self.device_id or self.source_entity_id or "",
                value,
                "skip" if self._outlier_filter.skip_processing else filtered_value,
            )
            if self._outlier_filter.skip_processing:
                return

        self._current_battery_level = value
        if (
            is_valid_level
            and self._previous_battery_level is not None
            and self.battery_low_template is None
        ):
            # Battery low event
            if self.battery_low != self._previous_battery_low:
                self.hass.bus.async_fire(
                    EVENT_BATTERY_THRESHOLD,
                    self.battery_level_event_data(
                        self.rounded_battery_level,
                        self.rounded_previous_battery_level,
                        reminder=False,
                    ),
                )

                _LOGGER.debug(
                    "battery_threshold event fired Low: %s via current_battery_level setter",
                    self.battery_low,
                )

            # Battery increased event
            level = float(value)
            previous_level = float(self._previous_battery_level)
            if (
                level > previous_level
                and level >= previous_level + self.battery_increased_threshold
            ):
                self._auto_replace_battery()
                self.hass.bus.async_fire(
                    EVENT_BATTERY_INCREASED,
                    self.battery_level_event_data(
                        self.rounded_battery_level, self.rounded_previous_battery_level
                    ),
                )

                _LOGGER.debug("battery_increased event fired")

        if is_valid_level:
            self.last_reported = dt_util.utcnow()
            self.last_reported_level = float(value)
            self._previous_battery_low = self.battery_low
            self._previous_battery_level = self._current_battery_level

        self.async_set_updated_data(None)

    def event_data(self, extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Return the data identifying this battery note in events and service responses."""
        return {
            ATTR_DEVICE_ID: self.device_id or "",
            ATTR_SOURCE_ENTITY_ID: self.source_entity_id or "",
            ATTR_AREA_NAME: self.area_name,
            ATTR_DEVICE_NAME: self.device_name,
            ATTR_BATTERY_TYPE_AND_QUANTITY: self.battery_type_and_quantity,
            ATTR_BATTERY_TYPE: self.battery_type,
            ATTR_BATTERY_QUANTITY: self.battery_quantity,
            ATTR_NOTE: self.battery_note,
            **(extra or {}),
        }

    @staticmethod
    def _binary_event_levels(battery_low: bool) -> tuple[int, int]:
        """Return nominal (level, previous level) for a binary battery low change."""
        return (0, 100) if battery_low else (100, 0)

    def battery_level_event_data(
        self,
        battery_level: float | None,
        previous_battery_level: float | None,
        reminder: bool | None = None,
    ) -> dict[str, Any]:
        """Return the data for battery threshold and increased events."""
        data = self.event_data(
            {
                ATTR_BATTERY_LOW: self.battery_low,
                ATTR_BATTERY_INCREASE_THRESHOLD: self.battery_increased_threshold,
                ATTR_BATTERY_LOW_THRESHOLD: self.battery_low_threshold,
                ATTR_BATTERY_LEVEL: battery_level,
                ATTR_PREVIOUS_BATTERY_LEVEL: previous_battery_level,
                ATTR_BATTERY_LAST_REPLACED: self.last_replaced,
            }
        )
        if reminder is not None:
            data[ATTR_BATTERY_THRESHOLD_REMINDER] = reminder
        return data

    @property
    def battery_type_and_quantity(self) -> str:
        """Merge battery type & quantity."""
        if self.battery_quantity and int(self.battery_quantity) > 1:
            return str(self.battery_quantity) + "× " + self.battery_type
        return self.battery_type

    @property
    def last_replaced(self) -> datetime | None:
        """Get the last replaced datetime."""
        if self.source_entity_id:
            entry = self.config_entry.runtime_data.store.async_get_entity(
                self.source_entity_id
            )
        else:
            entry = self.config_entry.runtime_data.store.async_get_device(
                self.device_id
            )

        if entry and LAST_REPLACED in entry and entry[LAST_REPLACED] is not None:
            dt_val = datetime.fromisoformat(str(entry[LAST_REPLACED]))
            return _ensure_utc(dt_val)
        return None

    @last_replaced.setter
    def last_replaced(self, value: datetime):
        """Set the last replaced datetime and store it."""
        entry = {
            LAST_REPLACED: _ensure_utc(value) if isinstance(value, datetime) else value
        }

        if self.source_entity_id:
            self.async_update_entity_config(entity_id=self.source_entity_id, data=entry)
        elif self.device_id:
            self.async_update_device_config(device_id=self.device_id, data=entry)

    @property
    def last_reported(self) -> datetime | None:
        """Get the last reported datetime."""

        if self.source_entity_id:
            entry = self.config_entry.runtime_data.store.async_get_entity(
                self.source_entity_id
            )
        else:
            entry = self.config_entry.runtime_data.store.async_get_device(
                self.device_id
            )

        if entry and LAST_REPORTED in entry and entry[LAST_REPORTED] is not None:
            dt_val = datetime.fromisoformat(str(entry[LAST_REPORTED]))
            return _ensure_utc(dt_val)

        return None

    @last_reported.setter
    def last_reported(self, value: datetime):
        """Set the last reported datetime and store it."""

        entry = {
            LAST_REPORTED: _ensure_utc(value) if isinstance(value, datetime) else value
        }

        if self.source_entity_id:
            self.async_update_entity_config(
                entity_id=self.source_entity_id,
                data=entry,
                save_delay=REPORTED_SAVE_DELAY,
            )
        else:
            assert self.device_id
            self.async_update_device_config(
                device_id=self.device_id, data=entry, save_delay=REPORTED_SAVE_DELAY
            )

    @property
    def last_reported_level(self) -> float | None:
        """Get the last reported level."""
        if self.source_entity_id:
            entry = self.config_entry.runtime_data.store.async_get_entity(
                self.source_entity_id
            )
        else:
            entry = self.config_entry.runtime_data.store.async_get_device(
                self.device_id
            )

        if entry and entry.get(LAST_REPORTED_LEVEL) is not None:
            last_reported_level = float(entry[LAST_REPORTED_LEVEL])
            return self._rounded_level(last_reported_level)
        return None

    @last_reported_level.setter
    def last_reported_level(self, value: float):
        """Set the last reported level and store it."""
        entry = {LAST_REPORTED_LEVEL: value}

        if self.source_entity_id:
            self.async_update_entity_config(
                entity_id=self.source_entity_id,
                data=entry,
                save_delay=REPORTED_SAVE_DELAY,
            )
        else:
            assert self.device_id
            self.async_update_device_config(
                device_id=self.device_id, data=entry, save_delay=REPORTED_SAVE_DELAY
            )

    @property
    def battery_low(self) -> bool:
        """Check if battery low against threshold."""
        if self.battery_low_template:
            return self.battery_low_template_state
        elif self.battery_percentage_template or self.wrapped_battery:
            if self.current_battery_level is not None and validate_is_float(
                self.current_battery_level
            ):
                return bool(
                    float(self.current_battery_level) < self.battery_low_threshold
                )
        elif self.wrapped_battery_low:
            return self.battery_low_binary_state

        return False

    @property
    def rounded_battery_level(self) -> float:
        """Return the battery level, rounded if preferred."""
        return self._rounded_level(self.current_battery_level)

    @property
    def rounded_previous_battery_level(self) -> float:
        """Return the previous battery level, rounded if preferred."""
        return self._rounded_level(self._previous_battery_level)

    def _rounded_level(self, value) -> float:
        """Round the level, if preferred."""
        if validate_is_float(value):
            return round(
                float(value),
                None
                if self.config_entry.runtime_data.domain_config.round_battery
                else 1,
            )
        else:
            return value

    async def _async_update_data(self) -> None:
        """Battery state is already current when a refresh is requested."""

    def async_update_device_config(
        self, device_id: str, data: dict, save_delay: float = SAVE_DELAY
    ):
        """Conditional create, update or remove device from store."""

        store = self.config_entry.runtime_data.store
        if ATTR_REMOVE in data:
            store.async_delete_device(device_id)
        elif device_id in store.devices:
            store.async_update_device(device_id, data, save_delay)
        else:
            store.async_create_device(device_id, data, save_delay)

    def async_update_entity_config(
        self, entity_id: str, data: dict, save_delay: float = SAVE_DELAY
    ):
        """Conditional create, update or remove entity from store."""

        store = self.config_entry.runtime_data.store
        if ATTR_REMOVE in data:
            store.async_delete_entity(entity_id)
        elif entity_id in store.entities:
            store.async_update_entity(entity_id, data, save_delay)
        else:
            store.async_create_entity(entity_id, data, save_delay)
