"""Tests for Battery Notes repairs."""

from collections.abc import Generator
from datetime import UTC, datetime
from unittest.mock import patch

import pytest
from custom_components.battery_notes.common import (
    composite_device_issue_id,
    missing_device_issue_id,
)
from custom_components.battery_notes.const import (
    ATTR_DEVICE_ID,
    CONF_SOURCE_ENTITY_ID,
    DOMAIN,
    LAST_REPLACED,
    LAST_REPORTED,
    LAST_REPORTED_LEVEL,
    PREVIOUS_ENTITY_LOW,
    PREVIOUS_ENTITY_PERCENTAGE,
)
from custom_components.battery_notes.repairs import CompositeDeviceIdRepairFlow
from custom_components.battery_notes.store import async_get_registry
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.repairs import (
    DOMAIN as REPAIRS_DOMAIN,
    repairs_flow_manager,
)
from homeassistant.const import CONF_DEVICE_ID, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component

from . import setup_integration

pytestmark = pytest.mark.usefixtures("mock_library_updater", "_mock_library_file")


@pytest.fixture
async def missing_device_repair_issue(
    hass: HomeAssistant,
    battery_note_config_entry: MockConfigEntry,
) -> str:
    """Create a missing-source issue for the saved note."""
    assert await async_setup_component(hass, REPAIRS_DOMAIN, {})
    await setup_integration(hass, battery_note_config_entry)
    entry = battery_note_config_entry
    subentry = next(iter(entry.subentries.values()))
    issue_id = missing_device_issue_id(subentry.subentry_id)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        config_entry_id=entry.entry_id,
        config_subentry_id=subentry.subentry_id,
        data={
            "entry_id": entry.entry_id,
            "subentry_id": subentry.subentry_id,
            "device_id": subentry.data.get(CONF_DEVICE_ID),
            "source_entity_id": subentry.data.get(CONF_SOURCE_ENTITY_ID),
        },
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="missing_device",
        translation_placeholders={"name": subentry.title},
    )
    return issue_id


async def test_missing_device_repair_completes_when_source_is_present(
    hass: HomeAssistant,
    battery_note_config_entry: MockConfigEntry,
    missing_device_repair_issue: str,
) -> None:
    """Test a recovered source clears the issue as soon as the repair opens."""
    subentry = next(iter(battery_note_config_entry.subentries.values()))
    repairs = repairs_flow_manager(hass)

    result = await repairs.async_init(
        DOMAIN, data={"issue_id": missing_device_repair_issue}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert battery_note_config_entry.subentries[subentry.subentry_id] is subentry
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, missing_device_repair_issue) is None
    )


@pytest.mark.parametrize("battery_note_source", ["entity"])
async def test_missing_device_repair_preserves_note_when_source_returns(
    hass: HomeAssistant,
    battery_note_config_entry: MockConfigEntry,
    battery_note_sensor: er.RegistryEntry,
    entity_registry: er.EntityRegistry,
    missing_device_repair_issue: str,
) -> None:
    """Test confirmation keeps a note whose source returns after the repair opens."""
    subentry = next(iter(battery_note_config_entry.subentries.values()))
    entity_registry.async_remove(battery_note_sensor.entity_id)
    hass.states.async_remove(battery_note_sensor.entity_id)
    repairs = repairs_flow_manager(hass)
    result = await repairs.async_init(
        DOMAIN, data={"issue_id": missing_device_repair_issue}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"

    restored_entity = entity_registry.async_get_or_create(
        battery_note_sensor.domain,
        battery_note_sensor.platform,
        battery_note_sensor.unique_id,
        device_id=battery_note_sensor.device_id,
    )
    assert restored_entity.entity_id == battery_note_sensor.entity_id
    result = await repairs.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert battery_note_config_entry.subentries[subentry.subentry_id] is subentry
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, missing_device_repair_issue) is None
    )


@pytest.fixture
def composite_device_id(
    hass: HomeAssistant,
    battery_note_device: dr.DeviceEntry,
    battery_note_sensor: er.RegistryEntry,  # noqa: ARG001
) -> Generator[str]:
    """Treat the source device as a legacy composite device."""
    registry = dr.async_get(hass)
    original_get = registry.async_get

    def get_device(
        device_id: str,
        *,
        include_child_devices: bool = True,
        include_main_devices: bool = True,
        include_composite_devices: bool = True,
    ) -> dr.AnyDeviceEntry | None:
        if device_id == battery_note_device.id and not include_composite_devices:
            return None
        return original_get(
            device_id,
            include_child_devices=include_child_devices,
            include_main_devices=include_main_devices,
            include_composite_devices=include_composite_devices,
        )

    with patch.object(registry, "async_get", side_effect=get_device):
        yield battery_note_device.id


@pytest.mark.usefixtures("composite_device_id")
async def test_composite_device_issue(
    hass: HomeAssistant,
    battery_note_config_entry: MockConfigEntry,
    battery_note_source: str,
) -> None:
    """Test only device notes on a composite device ask to select a device again."""
    await setup_integration(hass, battery_note_config_entry)
    subentry = next(iter(battery_note_config_entry.subentries.values()))

    issue = ir.async_get(hass).async_get_issue(
        DOMAIN, composite_device_issue_id(subentry.subentry_id)
    )

    assert (issue is not None) is (battery_note_source == "device")


@pytest.mark.parametrize("battery_note_source", ["entity"])
@pytest.mark.parametrize("source_device", ["split", "standalone"])
@pytest.mark.usefixtures("composite_device_id")
async def test_composite_entity_note_uses_current_device(
    hass: HomeAssistant,
    battery_note_config_entry: MockConfigEntry,
    battery_note_device: dr.DeviceEntry,
    battery_note_sensor: er.RegistryEntry,
    source_device: str,
) -> None:
    """Test entity notes follow a split source device without losing history."""
    split_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=battery_note_device.config_entry_id,
        identifiers={("test", "split-door-sensor")},
        name="Door sensor",
    )
    current_device_id = {"split": split_device.id, "standalone": None}[source_device]
    entity_registry = er.async_get(hass)
    entity_registry.async_update_entity(
        battery_note_sensor.entity_id, device_id=current_device_id
    )
    # Keep the source unavailable so setup cannot replace its stored report.
    hass.states.async_set(battery_note_sensor.entity_id, STATE_UNAVAILABLE)
    store = await async_get_registry(hass)
    history = {
        LAST_REPLACED: datetime(2025, 12, 1, tzinfo=UTC),
        LAST_REPORTED: datetime(2026, 1, 1, tzinfo=UTC),
        LAST_REPORTED_LEVEL: 55.0,
    }
    store.async_create_entity(battery_note_sensor.entity_id, history)

    await setup_integration(hass, battery_note_config_entry)
    subentry = next(iter(battery_note_config_entry.subentries.values()))
    coordinator = battery_note_config_entry.runtime_data.subentry_coordinators[
        subentry.subentry_id
    ]

    assert subentry.data[CONF_DEVICE_ID] == battery_note_device.id
    assert coordinator.device_id == current_device_id
    assert coordinator.event_data()[ATTR_DEVICE_ID] == (current_device_id or "")
    assert (
        ir.async_get(hass).async_get_issue(
            DOMAIN, composite_device_issue_id(subentry.subentry_id)
        )
        is None
    )
    for domain, suffix in (
        ("sensor", "battery_plus"),
        ("binary_sensor", "battery_low"),
    ):
        entity_id = entity_registry.async_get_entity_id(
            domain, DOMAIN, f"{subentry.unique_id}_{suffix}"
        )
        assert entity_id is not None
        assert entity_registry.async_get(entity_id).device_id == current_device_id
    assert store.async_get_entity(battery_note_sensor.entity_id) == {
        "entity_id": battery_note_sensor.entity_id,
        **history,
        PREVIOUS_ENTITY_PERCENTAGE: battery_note_sensor.entity_id,
        PREVIOUS_ENTITY_LOW: None,
    }
    assert coordinator.last_replaced == history[LAST_REPLACED]
    assert coordinator.last_reported == history[LAST_REPORTED]
    assert coordinator.last_reported_level == history[LAST_REPORTED_LEVEL]


@pytest.mark.parametrize("battery_note_source", ["device"])
async def test_composite_device_repair(
    hass: HomeAssistant,
    battery_note_config_entry: MockConfigEntry,
    battery_note_device: dr.DeviceEntry,
    composite_device_id: str,
) -> None:
    """Test selecting a split device relinks the note with a single reload."""
    await setup_integration(hass, battery_note_config_entry)
    subentry = next(iter(battery_note_config_entry.subentries.values()))
    issue_id = composite_device_issue_id(subentry.subentry_id)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.config_entry_id == battery_note_config_entry.entry_id
    assert issue.config_subentry_id == subentry.subentry_id
    split_device = dr.async_get(hass).async_get_or_create(
        config_entry_id=battery_note_device.config_entry_id,
        identifiers={("test", "split-door-sensor")},
        name="Door sensor",
    )
    flow = CompositeDeviceIdRepairFlow(battery_note_config_entry, subentry)
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "repair"

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload_entry:
        result = await flow.async_step_select_device({CONF_DEVICE_ID: split_device.id})
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert reload_entry.call_count == 1
    subentry = battery_note_config_entry.subentries[subentry.subentry_id]
    assert subentry.data[CONF_DEVICE_ID] == split_device.id
    assert composite_device_id != split_device.id
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
