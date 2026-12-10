"""Battery Notes integration for Home Assistant.

For more details about this integration, please refer to
https://github.com/andrew-codechimp/ha-battery-notes
"""

from __future__ import annotations

import logging
import re
from copy import copy
from datetime import datetime
from functools import partial
from types import MappingProxyType

import probatio
from awesomeversion.awesomeversion import AwesomeVersion

from homeassistant.config_entries import (
    SIGNAL_CONFIG_ENTRY_CHANGED,
    SOURCE_IGNORE,
    ConfigEntry,
    ConfigEntryChange,
    ConfigEntryState,
    ConfigSubentry,
)
from homeassistant.const import (
    CONF_DEVICE_ID,
    __version__ as HA_VERSION,  # noqa: N812
)
from homeassistant.core import HassJob, HomeAssistant
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    helper_integration,
    issue_registry as ir,
)
from homeassistant.helpers.device import async_entity_id_to_device_id
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.importlib import async_import_module
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.typing import ConfigType

from .common import (
    async_unhide_source_batteries,
    composite_device_issue_id,
    is_composite_device_id,
    missing_device_issue_id,
)
from .const import (
    CONF_ADVANCED_SETTINGS,
    CONF_AUTO_REPLACE_BATTERY,
    CONF_BATTERY_LOW_TEMPLATE,
    CONF_BATTERY_QUANTITY,
    CONF_BATTERY_TYPE,
    CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD,
    CONF_DEFAULT_BATTERY_LOW_THRESHOLD,
    CONF_DEVICE_NAME,
    CONF_ENABLE_AUTODISCOVERY,
    CONF_ENABLE_BATTERY_TYPE,
    CONF_ENABLE_REPLACED,
    CONF_ENABLE_REPLACED_BUTTON,
    CONF_ENABLE_REPLACED_SENSOR,
    CONF_FILTER_OUTLIERS,
    CONF_HIDE_BATTERY,
    CONF_HIDE_BATTERY_LOW,
    CONF_HW_VERSION,
    CONF_MANUFACTURER,
    CONF_MODEL,
    CONF_MODEL_ID,
    CONF_ROUND_BATTERY,
    CONF_SHOW_ALL_DEVICES,
    CONF_SOURCE_ENTITY_ID,
    CONF_USER_LIBRARY,
    CONFIG_VERSION,
    DEFAULT_BATTERY_INCREASE_THRESHOLD,
    DEFAULT_BATTERY_LOW_THRESHOLD,
    DOMAIN,
    ISSUE_COMPOSITE_DEVICE_PREFIX,
    ISSUE_DEPRECATED_YAML,
    ISSUE_MISSING_DEVICE_PREFIX,
    MIN_HA_VERSION,
    NAME as INTEGRATION_NAME,
    PLATFORMS,
    SUBENTRY_BATTERY_NOTE,
)
from .coordinator import (
    MY_KEY,
    BatteryNotesConfigEntry,
    BatteryNotesData,
    BatteryNotesDomainConfig,
    BatteryNotesSubentryCoordinator,
)
from .discovery import DiscoveryManager
from .library import DATA_LIBRARY, Library
from .library_updater import LibraryUpdater
from .store import async_get_registry

_LOGGER = logging.getLogger(__name__)

DISCOVERY_DELAY = 10
CONFIG_SCHEMA = probatio.Schema(
    {
        DOMAIN: probatio.All(
            probatio.Schema(
                {
                    probatio.Optional(
                        CONF_ENABLE_AUTODISCOVERY, default=True
                    ): cv.boolean,
                    probatio.Optional(CONF_USER_LIBRARY, default=""): cv.string,
                    probatio.Optional(CONF_SHOW_ALL_DEVICES, default=False): cv.boolean,
                    probatio.Optional(CONF_ENABLE_REPLACED, default=True): cv.boolean,
                    probatio.Optional(CONF_HIDE_BATTERY, default=False): cv.boolean,
                    probatio.Optional(CONF_HIDE_BATTERY_LOW, default=False): cv.boolean,
                    probatio.Optional(CONF_ROUND_BATTERY, default=False): cv.boolean,
                    probatio.Optional(
                        CONF_DEFAULT_BATTERY_LOW_THRESHOLD,
                        default=DEFAULT_BATTERY_LOW_THRESHOLD,
                    ): cv.positive_int,
                    probatio.Optional(
                        CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD,
                        default=DEFAULT_BATTERY_INCREASE_THRESHOLD,
                    ): cv.positive_int,
                },
            ),
        ),
    },
    extra=probatio.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Integration setup."""

    if AwesomeVersion(HA_VERSION) < AwesomeVersion(MIN_HA_VERSION):  # pragma: no cover
        msg = (
            "This integration requires at least Home Assistant version "
            f"{MIN_HA_VERSION}, you are running version {HA_VERSION}. "
            "Please upgrade Home Assistant to continue using this integration."
        )
        _LOGGER.critical(msg)
        return False

    await async_migrate_integration(hass, config)

    store = await async_get_registry(hass)

    domain_config = BatteryNotesDomainConfig(
        store=store,
    )

    hass.data[MY_KEY] = domain_config
    hass.data[DATA_LIBRARY] = Library(hass)

    # Service schemas require Home Assistant 2026.12.
    services = await async_import_module(hass, f"{__name__}.services")
    services.async_setup_services(hass)

    return True


async def async_setup_entry(
    hass: HomeAssistant, config_entry: BatteryNotesConfigEntry
) -> None:
    """Set up a config entry."""

    domain_config = hass.data[MY_KEY]
    assert domain_config.store
    download_library = not domain_config.skip_library_download

    domain_config.show_all_devices = config_entry.options[CONF_SHOW_ALL_DEVICES]
    domain_config.hide_battery = config_entry.options[CONF_HIDE_BATTERY]
    domain_config.round_battery = config_entry.options[CONF_ROUND_BATTERY]
    domain_config.default_battery_low_threshold = config_entry.options[
        CONF_DEFAULT_BATTERY_LOW_THRESHOLD
    ]
    domain_config.default_battery_increased_threshold = config_entry.options[
        CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD
    ]
    domain_config.auto_replace_battery = config_entry.options.get(
        CONF_AUTO_REPLACE_BATTERY, False
    )

    advanced_settings = config_entry.options[CONF_ADVANCED_SETTINGS]
    domain_config.enable_autodiscovery = advanced_settings[CONF_ENABLE_AUTODISCOVERY]
    domain_config.enable_replaced_button = advanced_settings[
        CONF_ENABLE_REPLACED_BUTTON
    ]
    domain_config.enable_replaced_sensor = advanced_settings[
        CONF_ENABLE_REPLACED_SENSOR
    ]
    domain_config.enable_battery_type = advanced_settings.get(
        CONF_ENABLE_BATTERY_TYPE, True
    )
    domain_config.hide_battery_low = advanced_settings.get(CONF_HIDE_BATTERY_LOW, False)
    # The options form omits the optional user library when it is cleared
    domain_config.user_library = advanced_settings.get(CONF_USER_LIBRARY, "")

    config_entry.runtime_data = BatteryNotesData(
        domain_config=domain_config,
        store=domain_config.store,
        loaded_subentries={
            subentry_id: copy(subentry)
            for subentry_id, subentry in config_entry.subentries.items()
        },
    )

    discovery_manager = DiscoveryManager(hass, domain_config)

    config_entry.runtime_data.subentry_coordinators = {}
    with ir.async_refresh_issues(
        hass,
        DOMAIN,
        issue_id_pattern=f"(?:{ISSUE_COMPOSITE_DEVICE_PREFIX}|{ISSUE_MISSING_DEVICE_PREFIX})",
        config_entry_id=config_entry.entry_id,
    ):
        for subentry in config_entry.get_subentries_of_type(SUBENTRY_BATTERY_NOTE):
            device_id = subentry.data.get(CONF_DEVICE_ID)
            issue_id = composite_device_issue_id(subentry.subentry_id)

            # Entity notes link through their entity and use its current device instead
            if (
                device_id is not None
                and not subentry.data.get(CONF_SOURCE_ENTITY_ID)
                and is_composite_device_id(hass, device_id)
            ):
                ir.async_create_issue(
                    hass,
                    DOMAIN,
                    issue_id,
                    config_entry_id=config_entry.entry_id,
                    config_subentry_id=subentry.subentry_id,
                    data={
                        "entry_id": config_entry.entry_id,
                        "subentry_id": subentry.subentry_id,
                    },
                    is_fixable=True,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="composite_device_id",
                    translation_placeholders={"name": subentry.title},
                )
            else:
                # Also clear issues raised before config-entry ownership.
                ir.async_delete_issue(hass, DOMAIN, issue_id, defer_to_refresh=True)

            coordinator = BatteryNotesSubentryCoordinator(hass, config_entry, subentry)
            config_entry.runtime_data.subentry_coordinators[subentry.subentry_id] = (
                coordinator
            )

            wrapped_entities = (
                coordinator.wrapped_battery,
                coordinator.wrapped_battery_low,
            )
            async_unhide_source_batteries(
                hass,
                domain_config.store,
                subentry.subentry_id,
                {
                    entity.id
                    for entity in wrapped_entities
                    if entity is not None and domain_config.hide_battery
                },
            )

            assert subentry.unique_id

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_CONFIG_ENTRY_CHANGED,
            partial(_async_reload_changed_subentries, hass, config_entry),
        )
    )

    library_updater = LibraryUpdater(hass)
    config_entry.async_on_unload(library_updater.async_start_daily_update())

    async def _async_delayed_discovery(now: datetime) -> None:  # noqa: ARG001
        """Update the library and do discovery."""
        if download_library:
            await library_updater.copy_schema()
            await library_updater.get_library_updates(startup=True)
        else:
            _LOGGER.debug("Subentries changed, skipping library download")

        # Always reload from disk, the user library option may have changed
        await hass.data[DATA_LIBRARY].load_libraries()

        if domain_config.enable_autodiscovery:
            await discovery_manager.start_discovery()
        else:
            _LOGGER.debug("Auto discovery disabled")

    # Let the system settle a bit before starting discovery
    config_entry.async_on_unload(
        async_call_later(
            hass,
            DISCOVERY_DELAY,
            HassJob(
                _async_delayed_discovery,
                "battery notes discovery",
                cancel_on_shutdown=True,
            ),
        )
    )


async def async_unload_entry(
    hass: HomeAssistant, config_entry: BatteryNotesConfigEntry
) -> None:
    """Unload a config entry."""

    await hass.config_entries.async_unload_platforms_or_raise(config_entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, config_entry: BatteryNotesConfigEntry
) -> None:
    """Battery Notes integration removed."""

    store = await async_get_registry(hass)

    for subentry in config_entry.get_subentries_of_type(SUBENTRY_BATTERY_NOTE):
        async_unhide_source_batteries(hass, store, subentry.subentry_id)


async def async_migrate_integration(hass: HomeAssistant, config: ConfigType) -> None:  # noqa: PLR0912, PLR0915
    """Migrate integration entry structure."""

    migrate_base_entry: ConfigEntry | None = None

    yaml_domain_config = config.get(DOMAIN)
    if yaml_domain_config is not None:
        async_create_issue(
            hass,
            DOMAIN,
            ISSUE_DEPRECATED_YAML,
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=IssueSeverity.WARNING,
            translation_key=ISSUE_DEPRECATED_YAML,
            translation_placeholders={
                "domain": DOMAIN,
                "integration_title": INTEGRATION_NAME,
            },
        )

    entries = sorted(
        hass.config_entries.async_entries(DOMAIN),
        key=lambda e: e.disabled_by is not None,
    )

    if not any(
        entry.version < 3 and entry.source != SOURCE_IGNORE for entry in entries
    ):
        return

    for entry in entries:
        if entry.version >= 3 and entry.unique_id == DOMAIN:
            # We have a V3 or greater entry, so we can use this as the base
            migrate_base_entry = entry
            break

    for entry in entries:
        if entry.version >= 3:
            continue

        if entry.source == SOURCE_IGNORE:
            continue

        if entry.disabled_by is not None:
            # We cannot migrate a disabled entry to a subentry, delete it instead
            await hass.config_entries.async_remove(entry.entry_id)
            continue

        # Tidy up data we accidentally added from discovery
        entry_data_dict = dict(entry.data)
        entry_data_dict.pop(CONF_DEVICE_NAME, None)
        entry_data_dict.pop(CONF_MANUFACTURER, None)
        entry_data_dict.pop(CONF_MODEL, None)
        entry_data_dict.pop(CONF_MODEL_ID, None)
        entry_data_dict.pop(CONF_HW_VERSION, None)

        if entry.version == 1 and CONF_BATTERY_TYPE in entry_data_dict:
            # Version 1 had a single config for qty & type, split them
            (
                entry_data_dict[CONF_BATTERY_TYPE],
                entry_data_dict[CONF_BATTERY_QUANTITY],
            ) = _split_battery_type(entry_data_dict[CONF_BATTERY_TYPE])

        subentry = ConfigSubentry(
            data=MappingProxyType(entry_data_dict),
            subentry_type=SUBENTRY_BATTERY_NOTE,
            title=entry.title,
            unique_id=entry.unique_id,
        )

        if not migrate_base_entry:
            if yaml_domain_config:
                options = {
                    CONF_SHOW_ALL_DEVICES: yaml_domain_config.get(
                        CONF_SHOW_ALL_DEVICES, False
                    ),
                    CONF_HIDE_BATTERY: yaml_domain_config.get(CONF_HIDE_BATTERY, False),
                    CONF_ROUND_BATTERY: yaml_domain_config.get(
                        CONF_ROUND_BATTERY, False
                    ),
                    CONF_DEFAULT_BATTERY_LOW_THRESHOLD: yaml_domain_config.get(
                        CONF_DEFAULT_BATTERY_LOW_THRESHOLD,
                        DEFAULT_BATTERY_LOW_THRESHOLD,
                    ),
                    CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD: yaml_domain_config.get(
                        CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD,
                        DEFAULT_BATTERY_INCREASE_THRESHOLD,
                    ),
                    CONF_ADVANCED_SETTINGS: {
                        CONF_ENABLE_AUTODISCOVERY: yaml_domain_config.get(
                            CONF_ENABLE_AUTODISCOVERY, True
                        ),
                        CONF_ENABLE_REPLACED: yaml_domain_config.get(
                            CONF_ENABLE_REPLACED, True
                        ),
                        CONF_USER_LIBRARY: yaml_domain_config.get(
                            CONF_USER_LIBRARY, ""
                        ),
                    },
                }
            else:
                options = {
                    CONF_SHOW_ALL_DEVICES: False,
                    CONF_HIDE_BATTERY: False,
                    CONF_ROUND_BATTERY: False,
                    CONF_DEFAULT_BATTERY_LOW_THRESHOLD: DEFAULT_BATTERY_LOW_THRESHOLD,
                    CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD: DEFAULT_BATTERY_INCREASE_THRESHOLD,
                    CONF_ADVANCED_SETTINGS: {
                        CONF_ENABLE_AUTODISCOVERY: True,
                        CONF_ENABLE_REPLACED: True,
                        CONF_USER_LIBRARY: "",
                    },
                }

            hass.config_entries.async_update_entry(
                entry,
                version=3,
                title=INTEGRATION_NAME,
                data={},
                options=options,
                unique_id=DOMAIN,
            )

            migrate_base_entry = entry

        hass.config_entries.async_add_subentry(migrate_base_entry, subentry)

        # Update entities unique_id to be the subentry
        entity_registry = er.async_get(hass)
        for entity_entry in entity_registry.entities.values():
            if entity_entry.config_entry_id == entry.entry_id:
                # Update the unique_id to be the subentry unique_id

                if "_" not in entity_entry.unique_id:
                    new_unique_id = f"{subentry.unique_id}_battery_type"
                else:
                    new_unique_id = f"{subentry.unique_id}_{entity_entry.unique_id.split('_', 1)[1]}"

                entity_disabled_by = entity_entry.disabled_by
                if entity_disabled_by:
                    entity_disabled_by = er.RegistryEntryDisabler.USER

                entity_registry.async_update_entity(
                    entity_entry.entity_id,
                    config_entry_id=migrate_base_entry.entry_id,
                    config_subentry_id=subentry.subentry_id,
                    disabled_by=entity_disabled_by,
                    new_unique_id=new_unique_id,
                )

        # Remove the config entry from the device
        source_device_id = subentry.data.get(CONF_DEVICE_ID, None)
        device_registry = dr.async_get(hass)
        source_device = device_registry.async_get(source_device_id)
        if source_device is None:
            source_device_id = None

        source_entity_id = subentry.data.get("source_entity_id", None)
        if source_entity_id:
            source_device_id = async_entity_id_to_device_id(hass, source_entity_id)

        if source_device_id:
            try:
                helper_integration.async_remove_helper_devices(
                    hass,
                    helper_config_entry_id=entry.entry_id,
                    source_device_id=source_device_id,
                    remove_all_devices=True,
                )
            except ValueError as ex:
                _LOGGER.debug(
                    "Error removing helper config entry from device during migration: %s",
                    ex,
                )

        # Remove the old config entry
        if entry.entry_id != migrate_base_entry.entry_id:
            await hass.config_entries.async_remove(entry.entry_id)

        _LOGGER.info(
            "Entry %s successfully migrated to subentry of %s.",
            entry.entry_id,
            migrate_base_entry.entry_id,
        )


def _split_battery_type(battery_type: str) -> tuple[str, int]:
    """Split a version 1 battery type like "2x AA" into type and quantity."""
    matches = re.search(r"^(\d+)(?=x)(?:x\s)(\w+$)|([\s\S]+)", battery_type)
    if not matches:
        return battery_type, 1
    if matches.group(1) is not None:
        return matches.group(2), int(matches.group(1))
    return matches.group(3), 1


async def async_migrate_entry(
    hass: HomeAssistant, config_entry: BatteryNotesConfigEntry
) -> None:
    """Migrate old config."""
    _LOGGER.debug(
        "Migrating configuration from version %s.%s",
        config_entry.version,
        config_entry.minor_version,
    )

    if config_entry.version < CONFIG_VERSION and config_entry.source == SOURCE_IGNORE:
        hass.config_entries.async_update_entry(config_entry, version=CONFIG_VERSION)
        return

    if config_entry.version == 3:
        for subentry in config_entry.subentries.values():
            # Migrate subentry settings to advanced_settings
            subentry_data_dict = dict(subentry.data)
            advanced_settings = {}

            advanced_settings[CONF_BATTERY_LOW_TEMPLATE] = subentry_data_dict.pop(
                CONF_BATTERY_LOW_TEMPLATE, None
            )

            advanced_settings[CONF_FILTER_OUTLIERS] = subentry_data_dict.pop(
                CONF_FILTER_OUTLIERS, False
            )

            subentry_data_dict[CONF_ADVANCED_SETTINGS] = advanced_settings

            hass.config_entries.async_update_subentry(
                config_entry,
                subentry,
                data=MappingProxyType(subentry_data_dict),
            )

        hass.config_entries.async_update_entry(
            config_entry, version=4, title=config_entry.title
        )

    if config_entry.version == 4:
        store = await async_get_registry(hass)
        if config_entry.options.get(CONF_HIDE_BATTERY, False):
            registry = er.async_get(hass)
            for entity in er.async_entries_for_config_entry(
                registry, config_entry.entry_id
            ):
                subentry_id = entity.config_subentry_id
                source_options = entity.options.get(DOMAIN)
                if (
                    entity.platform != DOMAIN
                    or subentry_id is None
                    or subentry_id not in config_entry.subentries
                    or config_entry.subentries[subentry_id].subentry_type
                    != SUBENTRY_BATTERY_NOTE
                    or not source_options
                ):
                    continue
                if not (source_entity_id := source_options.get("entity_id")):
                    continue
                source = registry.async_get(source_entity_id)
                if source and source.hidden_by == er.RegistryEntryHider.INTEGRATION:
                    store.async_set_hidden_entities(
                        subentry_id,
                        store.hidden_entities.get(subentry_id, set()) | {source.id},
                    )
        await store.async_save()
        hass.config_entries.async_update_entry(config_entry, version=5)

    if config_entry.version == 5:
        options = config_entry.options
        advanced_settings = dict(options.get(CONF_ADVANCED_SETTINGS, {}))
        enable_replaced = advanced_settings.pop(CONF_ENABLE_REPLACED, True)
        advanced_settings.setdefault(CONF_ENABLE_REPLACED_SENSOR, enable_replaced)
        advanced_settings.setdefault(CONF_ENABLE_REPLACED_BUTTON, enable_replaced)
        hass.config_entries.async_update_entry(
            config_entry,
            version=CONFIG_VERSION,
            options={**options, CONF_ADVANCED_SETTINGS: advanced_settings},
        )


async def _async_reload_changed_subentries(
    hass: HomeAssistant,
    config_entry: BatteryNotesConfigEntry,
    change: ConfigEntryChange,
    updated_entry: ConfigEntry,
) -> None:
    """Clean up removed notes and reload after a subentry change."""
    if (
        change is not ConfigEntryChange.UPDATED
        or updated_entry is not config_entry
        or config_entry.state is not ConfigEntryState.LOADED
        or config_entry.runtime_data.loaded_subentries == config_entry.subentries
    ):
        return

    for subentry in config_entry.runtime_data.loaded_subentries.values():
        if subentry.subentry_id not in config_entry.subentries:
            await _async_remove_subentry(
                hass, config_entry, subentry, remove_store_entries=False
            )

    domain_config = config_entry.runtime_data.domain_config
    domain_config.skip_library_download = True
    try:
        await hass.config_entries.async_reload(config_entry.entry_id)
    finally:
        domain_config.skip_library_download = False


async def _async_remove_subentry(
    hass: HomeAssistant,
    config_entry: BatteryNotesConfigEntry,
    subentry: ConfigSubentry,
    remove_store_entries: bool,
) -> None:
    """Remove a sub entry."""
    _LOGGER.debug(
        "Removing sub entry %s from config entry %s",
        subentry.subentry_id,
        config_entry.entry_id,
    )

    assert config_entry.runtime_data.subentry_coordinators
    coordinator = config_entry.runtime_data.subentry_coordinators.get(
        subentry.subentry_id
    )
    assert coordinator

    # Core clears linked issues; older issues can lack a subentry link.
    issue_registry = ir.async_get(hass)
    for issue_id in (
        missing_device_issue_id(subentry.subentry_id),
        composite_device_issue_id(subentry.subentry_id),
    ):
        issue = issue_registry.async_get_issue(DOMAIN, issue_id)
        if issue is not None and issue.config_subentry_id is None:
            ir.async_delete_issue(hass, DOMAIN, issue_id)

    # Remove store entries
    if remove_store_entries:
        store = coordinator.config_entry.runtime_data.store

        if coordinator.source_entity_id:
            store.async_delete_entity(coordinator.source_entity_id)
        elif coordinator.device_id:
            store.async_delete_device(coordinator.device_id)

    async_unhide_source_batteries(
        hass, config_entry.runtime_data.store, subentry.subentry_id
    )
    entity_registry = er.async_get(hass)

    config_entry.runtime_data.subentry_coordinators.pop(subentry.subentry_id)

    entities_to_remove = [
        entity_entry.entity_id
        for entity_entry in entity_registry.entities.values()
        if entity_entry.config_entry_id == config_entry.entry_id
        and entity_entry.config_subentry_id == subentry.subentry_id
    ]

    for entity_id in entities_to_remove:
        entity_registry.async_remove(entity_id)
        _LOGGER.debug(
            "Removed entity %s for subentry %s", entity_id, subentry.subentry_id
        )
