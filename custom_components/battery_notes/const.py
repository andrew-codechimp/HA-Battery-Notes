"""Constants for battery_notes."""

from logging import Logger, getLogger
from typing import Final

import probatio

from homeassistant.const import Platform
from homeassistant.helpers import config_validation as cv

LOGGER: Logger = getLogger(__package__)

MIN_HA_VERSION = "2026.10.0"

DOMAIN = "battery_notes"
NAME = "Battery Notes"
LAST_REPLACED = "battery_last_replaced"
LAST_REPORTED = "battery_last_reported"
LAST_REPORTED_LEVEL = "battery_last_reported_level"

DEFAULT_BATTERY_LOW_THRESHOLD = 10
DEFAULT_BATTERY_INCREASE_THRESHOLD = 25
STATE_WRITE_INTERVAL_SECONDS = 3600  # 1 hour
DEFAULT_LIBRARY_URL = "https://battery-notes-data.codechimp.org/library.json"
FALLBACK_LIBRARY_URL = "https://raw.githubusercontent.com/andrew-codechimp/HA-Battery-Notes/main/library/library.json"  # pylint: disable=line-too-long

CONF_SOURCE_ENTITY_ID = "source_entity_id"
CONF_BATTERY_TYPE = "battery_type"
CONF_BATTERY_QUANTITY = "battery_quantity"
CONF_NOTE = "note"
CONF_BATTERY_INCREASE_THRESHOLD = "battery_increase_threshold"
CONF_BATTERY_LOW_THRESHOLD = "battery_low_threshold"
CONF_BATTERY_LOW_THRESHOLD_GROUP = "battery_low_threshold_group"
CONF_BATTERY_LOW_THRESHOLD_GROUPS = "battery_low_threshold_groups"
CONF_ENABLE_AUTODISCOVERY = "enable_autodiscovery"
CONF_USER_LIBRARY = "user_library"
CONF_MODEL = "model"
CONF_MODEL_ID = "model_id"
CONF_HW_VERSION = "hw_version"
CONF_MANUFACTURER = "manufacturer"
CONF_DEVICE_NAME = "device_name"
CONF_INTEGRATION_NAME = "integration_name"
CONF_SHOW_ALL_DEVICES = "show_all_devices"
CONF_ENABLE_REPLACED = "enable_replaced"
CONF_AUTO_REPLACE_BATTERY = "auto_replace_battery"
CONF_DEFAULT_BATTERY_INCREASE_THRESHOLD = "battery_increase_threshold"
CONF_DEFAULT_BATTERY_LOW_THRESHOLD = "default_battery_low_threshold"
CONF_HIDE_BATTERY = "hide_battery"
CONF_ROUND_BATTERY = "round_battery"
CONF_BATTERY_LOW_TEMPLATE = "battery_low_template"
CONF_BATTERY_PERCENTAGE_TEMPLATE = "battery_percentage_template"
CONF_FILTER_OUTLIERS = "filter_outliers"
CONF_RETAIN_STATE = "retain_state"
CONF_ADVANCED_SETTINGS = "advanced_settings"
CONF_HIDE_BATTERY_LOW = "hide_battery_low"

DATA_LIBRARY = "library"

SERVICE_BATTERY_REPLACED = "set_battery_replaced"
SERVICE_DATA_DATE_TIME_REPLACED = "datetime_replaced"

SERVICE_CHECK_BATTERY_LAST_REPORTED = "check_battery_last_reported"
SERVICE_DATA_DAYS_LAST_REPORTED = "days_last_reported"

SERVICE_CHECK_BATTERY_LAST_REPLACED = "check_battery_last_replaced"
SERVICE_DATA_DAYS_LAST_REPLACED = "days_last_replaced"

SERVICE_CHECK_BATTERY_LOW = "check_battery_low"
SERVICE_DATA_RAISE_EVENTS = "raise_events"

EVENT_BATTERY_THRESHOLD = "battery_notes_battery_threshold"
EVENT_BATTERY_INCREASED = "battery_notes_battery_increased"
EVENT_BATTERY_NOT_REPLACED = "battery_notes_battery_not_replaced"
EVENT_BATTERY_NOT_REPORTED = "battery_notes_battery_not_reported"
EVENT_BATTERY_REPLACED = "battery_notes_battery_replaced"

ATTR_AREA_NAME = "area_name"
ATTR_DEVICE_ID = "device_id"
ATTR_SOURCE_ENTITY_ID = "source_entity_id"
ATTR_REMOVE = "remove"
ATTR_BATTERY_QUANTITY = "battery_quantity"
ATTR_BATTERY_TYPE = "battery_type"
ATTR_NOTE = "note"
ATTR_BATTERY_TYPE_AND_QUANTITY = "battery_type_and_quantity"
ATTR_BATTERY_LAST_REPLACED = "battery_last_replaced"
ATTR_BATTERY_LOW = "battery_low"
ATTR_BATTERY_INCREASE_THRESHOLD = "battery_increase_threshold"
ATTR_BATTERY_LOW_THRESHOLD = "battery_low_threshold"
ATTR_DEVICE_NAME = "device_name"
ATTR_BATTERY_LEVEL = "battery_level"
ATTR_BATTERY_LAST_REPLACED_DAYS = "battery_last_replaced_days"
ATTR_BATTERY_LAST_REPORTED = "battery_last_reported"
ATTR_BATTERY_LAST_REPORTED_DAYS = "battery_last_reported_days"
ATTR_BATTERY_LAST_REPORTED_LEVEL = "battery_last_reported_level"
ATTR_PREVIOUS_BATTERY_LEVEL = "previous_battery_level"
ATTR_BATTERY_THRESHOLD_REMINDER = "reminder"

WINDOW_SIZE_UNIT_NUMBER_EVENTS = 1
WINDOW_SIZE_UNIT_TIME = 2

ISSUE_DEPRECATED_YAML = "deprecated_yaml"

SERVICE_BATTERY_REPLACED_SCHEMA = probatio.All(
    probatio.Schema(
        {
            probatio.Optional(ATTR_DEVICE_ID): cv.string,
            probatio.Optional(ATTR_SOURCE_ENTITY_ID): cv.string,
            probatio.Optional(SERVICE_DATA_DATE_TIME_REPLACED): cv.datetime,
        }
    ),
    cv.has_at_least_one_key(ATTR_DEVICE_ID, ATTR_SOURCE_ENTITY_ID),
)

SERVICE_CHECK_BATTERY_LAST_REPLACED_SCHEMA = probatio.Schema(
    {
        probatio.Required(SERVICE_DATA_DAYS_LAST_REPLACED): cv.positive_int,
        probatio.Optional(SERVICE_DATA_RAISE_EVENTS, default=True): cv.boolean,
    }
)

SERVICE_CHECK_BATTERY_LAST_REPORTED_SCHEMA = probatio.Schema(
    {
        probatio.Required(SERVICE_DATA_DAYS_LAST_REPORTED): cv.positive_int,
        probatio.Optional(SERVICE_DATA_RAISE_EVENTS, default=True): cv.boolean,
    }
)

SERVICE_CHECK_BATTERY_LOW_SCHEMA = probatio.Schema(
    {
        probatio.Optional(SERVICE_DATA_RAISE_EVENTS, default=True): cv.boolean,
    }
)

PLATFORMS: Final = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
]

SUBENTRY_BATTERY_NOTE = "battery_note"
