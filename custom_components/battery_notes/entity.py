"""Entity for battery_notes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import override

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device import async_entity_id_to_device_id
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.event import (
    EventStateChangedData,
    EventStateReportedData,
    async_track_entity_registry_updated_event,
    async_track_state_change_event,
    async_track_state_report_event,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .coordinator import BatteryNotesDomainConfig, BatteryNotesSubentryCoordinator


@dataclass(frozen=True, kw_only=True)
class BatteryNotesEntityDescription(EntityDescription):
    """Describe a Battery Notes entity.

    Attributes
    ----------
    unique_id_suffix
        Appended to the subentry unique ID for stable registry identity.
        Changing it requires a registry migration.
    object_id_base
        English entity-name component used in HA's preferred entity ID format.
    allow_source_device_fallback
        Allow attachment through the source entity's device when True.

    """

    unique_id_suffix: str
    object_id_base: str
    allow_source_device_fallback: bool = True


class BatteryNotesEntity(CoordinatorEntity[BatteryNotesSubentryCoordinator]):
    """Base class for Battery Notes entities."""

    coordinator: BatteryNotesSubentryCoordinator
    entity_description: BatteryNotesEntityDescription

    def __init__(
        self,
        hass: HomeAssistant,
        entity_description: BatteryNotesEntityDescription,
        coordinator: BatteryNotesSubentryCoordinator,
    ) -> None:
        """Initialize the base entity."""
        super().__init__(coordinator)

        self.entity_description = entity_description
        self.coordinator = coordinator

        self._attr_has_entity_name = True

        self._associate_device(hass)
        self._attr_translation_placeholders = self._generate_translation_placeholders()

    @property
    @override
    def suggested_object_id(self) -> str:
        """Use English entity components while HA applies the entity ID format."""
        name = self.entity_description.object_id_base
        return slugify(f"{self._attr_translation_placeholders['device_name']}{name}")

    @property
    def domain_config(self) -> BatteryNotesDomainConfig:
        """Return the integration options shared by all battery notes."""
        return self.coordinator.config_entry.runtime_data.domain_config

    @property
    def available(self) -> bool:
        """Return if entity is available.

        CoordinatorEntity only reports the coordinator update status, also honour
        _attr_available which entities clear while their source is unavailable.
        """
        return super().available and self._attr_available

    @callback
    def _async_track_wrapped_source(
        self,
        source: er.RegistryEntry,
        on_rename: Callable[[er.RegistryEntry], None],
        on_state_change: Callable[
            [Event[EventStateChangedData]], Awaitable[None] | None
        ],
        on_state_report: Callable[[Event[EventStateReportedData]], Awaitable[None]]
        | None = None,
    ) -> None:
        """Follow the current ID of a wrapped source."""
        registry = er.async_get(self.hass)
        unsubscribers: list[CALLBACK_TYPE] = []

        @callback
        def _async_unsubscribe() -> None:
            for unsubscribe in unsubscribers:
                unsubscribe()
            unsubscribers.clear()

        @callback
        def _async_registry_updated(
            event: Event[er.EventEntityRegistryUpdatedData],
        ) -> None:
            if "old_entity_id" not in event.data:
                return
            if (renamed := registry.async_get(source.id)) is None:
                return
            _async_unsubscribe()
            on_rename(renamed)
            _async_subscribe(renamed.entity_id)

        @callback
        def _async_subscribe(entity_id: str) -> None:
            unsubscribers.append(
                async_track_entity_registry_updated_event(
                    self.hass, entity_id, _async_registry_updated
                )
            )
            unsubscribers.append(
                async_track_state_change_event(self.hass, entity_id, on_state_change)
            )
            if on_state_report is not None:
                unsubscribers.append(
                    async_track_state_report_event(
                        self.hass, entity_id, on_state_report
                    )
                )

        self.async_on_remove(_async_unsubscribe)
        _async_subscribe(source.entity_id)

    def _associate_device(self, hass: HomeAssistant) -> None:
        """Set up device association."""

        device_registry = dr.async_get(hass)
        if self.coordinator.device_id and (
            device_entry := device_registry.async_get(
                self.coordinator.device_id, include_composite_devices=False
            )
        ):
            # Attach to the device_id
            self.device_entry = device_entry
        elif (
            self.entity_description.allow_source_device_fallback
            and self.coordinator.source_entity_id
        ):
            device_id = async_entity_id_to_device_id(
                hass, self.coordinator.source_entity_id
            )
            # source_entity_id is attached to a device, use that and add
            if device_id and (
                device_entry := device_registry.async_get(
                    device_id, include_composite_devices=False
                )
            ):
                self.device_entry = device_entry
        else:
            # No device, leave hanging
            self.device_entry = None

    def _generate_translation_placeholders(self) -> Mapping[str, str]:
        """Generate translation placeholders."""
        if self.device_entry is None:
            return {"device_name": self.coordinator.device_name + " "}
        if self.coordinator.source_entity_id and (
            source_name := self.coordinator.source_entity_name
        ):
            return {"device_name": source_name + " "}
        return {"device_name": ""}
