"""Library updater."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import file_digest, sha256
from http import HTTPStatus
from pathlib import Path

import aiohttp
from aiohttp import hdrs

from homeassistant.const import CONTENT_TYPE_JSON
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_utc_time_change
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import (
    DEFAULT_LIBRARY_URL,
    DOMAIN,
    FALLBACK_LIBRARY_URL,
)
from .coordinator import MY_KEY
from .discovery import DiscoveryManager
from .library import DATA_LIBRARY

_LOGGER = logging.getLogger(__name__)

DATA_LIBRARY_UPDATE_LOCK: HassKey[asyncio.Lock] = HassKey(
    f"{DOMAIN}_library_update_lock"
)
DATA_LIBRARY_CACHE: HassKey[LibraryCache] = HassKey(f"{DOMAIN}_library_cache")

HEADERS = {
    "User-Agent": "BatteryNotes",
    "Content-Type": CONTENT_TYPE_JSON,
    "Accept-Encoding": "gzip",
}


@dataclass(frozen=True, slots=True)
class LibraryCache:
    """HTTP validator for the installed community library."""

    url: str
    etag: str
    sha256: str


@dataclass(frozen=True, slots=True)
class LibraryDownload:
    """Library response, with no content on HTTP 304."""

    content: str | None
    etag: str | None = None


class LibraryUpdaterClientError(Exception):
    """Exception to indicate a general API error."""


class LibraryUpdaterClientCommunicationError(LibraryUpdaterClientError):
    """Exception to indicate a communication error."""


def _library_digest(path: Path) -> str | None:
    """Hash the installed file if it can be read."""
    try:
        with path.open("rb") as library_file:
            return file_digest(library_file, "sha256").hexdigest()
    except OSError:
        return None


def _write_library(path: Path, content: str) -> str:
    """Replace the library atomically and return the digest of the saved bytes."""
    payload = content.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_file = path.with_suffix(".json.tmp")
    temp_file.write_bytes(payload)
    temp_file.replace(path)
    return sha256(payload).hexdigest()


class LibraryUpdater:
    """Library updater."""

    def __init__(self, hass: HomeAssistant):
        """Initialize the library updater."""
        self.hass = hass
        self._update_lock = hass.data.setdefault(
            DATA_LIBRARY_UPDATE_LOCK, asyncio.Lock()
        )

        self._client = LibraryUpdaterClient(session=async_get_clientsession(hass))

    @callback
    def async_start_daily_update(self) -> CALLBACK_TYPE:
        """Fire the library check every 24 hours from just before now, return the unsubscribe callback."""
        refresh_time = dt_util.utcnow() - timedelta(hours=0, minutes=1)
        return async_track_utc_time_change(
            self.hass,
            self.timer_update,
            hour=refresh_time.hour,
            minute=refresh_time.minute,
            second=refresh_time.second,
        )

    async def timer_update(self, now: datetime) -> None:  # noqa: ARG002
        """Need to update the library."""
        if await self.time_to_update_library(23) is False:
            return

        await self.get_library_updates()

        await self.hass.data[DATA_LIBRARY].load_libraries()

        domain_config = self.hass.data[MY_KEY]

        if domain_config and domain_config.enable_autodiscovery:
            discovery_manager = DiscoveryManager(self.hass, domain_config)
            await discovery_manager.start_discovery()
        else:
            _LOGGER.debug("Auto discovery disabled")

    async def get_library_updates(self, startup: bool = False) -> None:
        """Make a call to get the latest library.json."""
        async with self._update_lock:
            await self._do_get_library_updates(startup)

    async def _do_get_library_updates(self, startup: bool = False) -> None:
        """Get library updates internally (must be called with lock held)."""
        _LOGGER.debug("Getting library updates")

        path = Path(self.hass.config.path(STORAGE_DIR, DOMAIN, "library.json"))

        cache = self.hass.data.get(DATA_LIBRARY_CACHE)
        if (
            cache is not None
            and await self.hass.async_add_executor_job(_library_digest, path)
            != cache.sha256
        ):
            cache = None

        for url in (DEFAULT_LIBRARY_URL, FALLBACK_LIBRARY_URL):
            etag = cache.etag if cache is not None and cache.url == url else None
            try:
                download = await self._client.async_get_data(url, etag=etag)
            except LibraryUpdaterClientError:
                continue
            break
        else:
            if not startup:
                _LOGGER.warning(
                    "Unable to update library from primary or fallback URLs, will retry later."
                )
            return

        if download.content is None:
            _LOGGER.debug("Library has not changed")
        elif not self.validate_json(download.content):
            _LOGGER.error("Library file is invalid, please update Battery Notes")
            return
        else:
            digest = await self.hass.async_add_executor_job(
                _write_library, path, download.content
            )
            if download.etag:
                self.hass.data[DATA_LIBRARY_CACHE] = LibraryCache(
                    url=url, etag=download.etag, sha256=digest
                )
            else:
                self.hass.data.pop(DATA_LIBRARY_CACHE, None)
            _LOGGER.debug("Updated library")

        if domain_config := self.hass.data.get(MY_KEY):
            domain_config.library_last_update = dt_util.utcnow()

    async def copy_schema(self):
        """Copy schema file to storage to be relative to downloaded library."""

        def _copy_schema(source: str, destination: str) -> None:
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            shutil.copyfile(source, destination)

        install_schema_path = os.path.join(os.path.dirname(__file__), "schema.json")
        storage_schema_path = self.hass.config.path(
            STORAGE_DIR, "battery_notes", "schema.json"
        )
        await self.hass.async_add_executor_job(
            _copy_schema,
            install_schema_path,
            storage_schema_path,
        )

    async def time_to_update_library(self, hours: int) -> bool:
        """Check when last updated and if OK to do a new library update."""
        try:
            domain_config = self.hass.data.get(MY_KEY)
            if not domain_config:
                return True

            if library_last_update := self.hass.data[MY_KEY].library_last_update:
                time_since_last_update = dt_util.utcnow() - library_last_update

                time_difference_in_hours = time_since_last_update / timedelta(hours=1)

                if time_difference_in_hours < hours:
                    _LOGGER.debug("Skipping library update, too recent")
                    return False

            return True
        except ConfigEntryNotReady:
            # Ignore as we are initial load
            return True

    def validate_json(self, content: str) -> bool:
        """Check if content is a library this version can use."""
        try:
            library = json.loads(content)
        except ValueError:
            return False

        return (
            isinstance(library, dict)
            and isinstance(library.get("version"), int)
            and library["version"] <= 1
            and isinstance(library.get("devices"), list)
            and len(library["devices"]) > 0
        )


class LibraryUpdaterClient:
    """Library downloader."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
    ) -> None:
        """Client to get latest library file from GitHub."""
        self._session = session

    async def async_get_data(
        self, url: str, *, etag: str | None = None
    ) -> LibraryDownload:
        """Download the library if it changed."""
        _LOGGER.debug("Updating library from %s", url)
        headers = {**HEADERS, hdrs.IF_NONE_MATCH: etag} if etag else HEADERS
        try:
            async with (
                asyncio.timeout(10),
                self._session.request(
                    "get", url, allow_redirects=True, headers=headers
                ) as response,
            ):
                if response.status == HTTPStatus.NOT_MODIFIED and etag:
                    return LibraryDownload(content=None)
                if response.status != HTTPStatus.OK:
                    raise LibraryUpdaterClientCommunicationError(  # noqa: TRY301
                        f"HTTP {response.status} error fetching information",
                    )
                return LibraryDownload(
                    await response.text(), response.headers.get(hdrs.ETAG)
                )

        except TimeoutError as exception:
            raise LibraryUpdaterClientCommunicationError(
                "Timeout error fetching information",
            ) from exception
        except (aiohttp.ClientError, socket.gaierror) as exception:
            raise LibraryUpdaterClientCommunicationError(
                "Error fetching information",
            ) from exception
        except Exception as exception:  # pylint: disable=broad-except
            raise LibraryUpdaterClientError(
                "Something really wrong happened!"
            ) from exception
