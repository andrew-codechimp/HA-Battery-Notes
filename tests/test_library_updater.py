"""Tests for library downloads and scheduled updates."""

import asyncio
import socket
from collections.abc import Callable, Generator
from datetime import timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, call, patch

import aiohttp
import pytest
from aiohttp import hdrs
from custom_components.battery_notes.const import (
    DEFAULT_LIBRARY_URL,
    FALLBACK_LIBRARY_URL,
)
from custom_components.battery_notes.coordinator import MY_KEY, BatteryNotesDomainConfig
from custom_components.battery_notes.library import DATA_LIBRARY, Library
from custom_components.battery_notes.library_updater import (
    HEADERS,
    LibraryDownload,
    LibraryUpdater,
    LibraryUpdaterClient,
    LibraryUpdaterClientCommunicationError,
    LibraryUpdaterClientError,
)
from custom_components.battery_notes.store import (
    STORAGE_KEY,
    STORAGE_VERSION_MAJOR,
    STORAGE_VERSION_MINOR,
)
from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant.common import (
    async_fire_time_changed,
    load_fixture,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import STORAGE_DIR
from homeassistant.util import dt as dt_util

LIBRARY_ETAG = 'W/"library-v1"'


@pytest.fixture(autouse=True)
def mock_library_client() -> Generator[MagicMock]:
    """Mock the downloader using the Mealie client fixture pattern."""
    with patch(
        "custom_components.battery_notes.library_updater.LibraryUpdaterClient",
        autospec=True,
    ) as mock_client:
        client = mock_client.return_value
        client.async_get_data.return_value = LibraryDownload(
            load_fixture("library.json")
        )
        yield client


@pytest.fixture
async def updater(hass: HomeAssistant, tmp_path: Path) -> LibraryUpdater:
    """Create an updater with isolated storage and real domain configuration."""
    hass.config.config_dir = str(tmp_path)
    hass.data[MY_KEY] = BatteryNotesDomainConfig()
    return LibraryUpdater(hass)


@pytest.mark.parametrize(
    "fallback",
    [pytest.param(False, id="primary"), pytest.param(True, id="fallback")],
)
@pytest.mark.usefixtures("freezer")
async def test_download_library(
    hass: HomeAssistant,
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
    fallback: bool,
) -> None:
    """Test successful downloads persist content and the last update time."""
    content = load_fixture("library.json")
    download = LibraryDownload(content)
    mock_library_client.async_get_data.side_effect = {
        False: [download],
        True: [LibraryUpdaterClientCommunicationError, download],
    }[fallback]

    await updater.get_library_updates()

    assert (
        mock_library_client.async_get_data.await_args_list
        == {
            False: [call(DEFAULT_LIBRARY_URL, etag=None)],
            True: [
                call(DEFAULT_LIBRARY_URL, etag=None),
                call(FALLBACK_LIBRARY_URL, etag=None),
            ],
        }[fallback]
    )
    library_path = Path(hass.config.path(STORAGE_DIR, "battery_notes", "library.json"))
    assert await hass.async_add_executor_job(library_path.read_text) == content
    assert hass.data[MY_KEY].library_last_update == dt_util.utcnow()
    library = Library(hass)
    await library.load_libraries()
    assert library.is_loaded


@pytest.mark.usefixtures("mock_library_client")
async def test_download_without_domain_config(
    hass: HomeAssistant,
    updater: LibraryUpdater,
) -> None:
    """Test initial downloads succeed before domain configuration is available."""
    del hass.data[MY_KEY]

    await updater.get_library_updates(startup=True)

    library_path = Path(hass.config.path(STORAGE_DIR, "battery_notes", "library.json"))
    assert await hass.async_add_executor_job(library_path.read_text) == load_fixture(
        "library.json"
    )
    assert MY_KEY not in hass.data


async def test_revalidate_library(
    hass: HomeAssistant,
    hass_storage: dict[str, object],
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Another updater in the same session shares the ETag and keeps the file."""
    content = load_fixture("library.json")
    mock_library_client.async_get_data.side_effect = [
        LibraryDownload(content, LIBRARY_ETAG),
        LibraryDownload(content=None),
    ]
    await updater.get_library_updates()

    path = Path(hass.config.path(STORAGE_DIR, "battery_notes", "library.json"))
    original = await hass.async_add_executor_job(path.stat)
    freezer.tick(timedelta(days=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done(wait_background_tasks=True)

    assert STORAGE_KEY not in hass_storage
    assert "battery_notes.library_cache" not in hass_storage
    await LibraryUpdater(hass).get_library_updates(startup=True)

    assert mock_library_client.async_get_data.await_args_list == [
        call(DEFAULT_LIBRARY_URL, etag=None),
        call(DEFAULT_LIBRARY_URL, etag=LIBRARY_ETAG),
    ]
    current = await hass.async_add_executor_job(path.stat)
    assert (current.st_ino, current.st_mtime_ns) == (
        original.st_ino,
        original.st_mtime_ns,
    )
    assert hass.data[MY_KEY].library_last_update == dt_util.utcnow()


async def test_startup_ignores_persisted_etag(
    updater: LibraryUpdater,
    hass_storage: dict[str, object],
    mock_library_client: MagicMock,
) -> None:
    """Startup checks with a fresh validator even if an older cache is on disk."""
    content = load_fixture("library.json")
    await updater.get_library_updates()
    mock_library_client.async_get_data.reset_mock()
    hass_storage[STORAGE_KEY] = {
        "version": STORAGE_VERSION_MAJOR,
        "minor_version": STORAGE_VERSION_MINOR,
        "data": {
            "library_cache": {
                "url": DEFAULT_LIBRARY_URL,
                "etag": LIBRARY_ETAG,
                "sha256": sha256(content.encode()).hexdigest(),
            }
        },
    }

    await LibraryUpdater(updater.hass).get_library_updates(startup=True)

    mock_library_client.async_get_data.assert_awaited_once_with(
        DEFAULT_LIBRARY_URL, etag=None
    )


@pytest.mark.parametrize(
    "change_file",
    [
        pytest.param(Path.unlink, id="missing"),
        pytest.param(partial(Path.write_text, data="changed"), id="changed"),
    ],
)
async def test_revalidate_requires_matching_local_file(
    hass: HomeAssistant,
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
    change_file: Callable[[Path], object],
) -> None:
    """A stale validator cannot stop the updater from restoring the library."""
    content = load_fixture("library.json")
    mock_library_client.async_get_data.return_value = LibraryDownload(
        content, LIBRARY_ETAG
    )
    await updater.get_library_updates()
    path = Path(hass.config.path(STORAGE_DIR, "battery_notes", "library.json"))
    await hass.async_add_executor_job(change_file, path)
    mock_library_client.async_get_data.reset_mock()

    await updater.get_library_updates()

    mock_library_client.async_get_data.assert_awaited_once_with(
        DEFAULT_LIBRARY_URL, etag=None
    )
    assert await hass.async_add_executor_job(path.read_text) == content


async def test_revalidate_fallback_library(
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
) -> None:
    """Each URL can revalidate only the file it supplied, even with identical bodies."""
    content = load_fixture("library.json")
    fallback_etag = '"fallback-v1"'
    mock_library_client.async_get_data.side_effect = [
        LibraryDownload(content, LIBRARY_ETAG),
        LibraryUpdaterClientCommunicationError,
        LibraryDownload(content, fallback_etag),
        LibraryUpdaterClientCommunicationError,
        LibraryDownload(content=None),
    ]

    await updater.get_library_updates()
    await updater.get_library_updates()
    await updater.get_library_updates()

    assert mock_library_client.async_get_data.await_args_list == [
        call(DEFAULT_LIBRARY_URL, etag=None),
        call(DEFAULT_LIBRARY_URL, etag=LIBRARY_ETAG),
        call(FALLBACK_LIBRARY_URL, etag=None),
        call(DEFAULT_LIBRARY_URL, etag=None),
        call(FALLBACK_LIBRARY_URL, etag=fallback_etag),
    ]


@pytest.mark.parametrize(
    "new_etag",
    [pytest.param(None, id="removed"), pytest.param('"library-v2"', id="changed")],
)
async def test_download_refreshes_validator(
    updater: LibraryUpdater, mock_library_client: MagicMock, new_etag: str | None
) -> None:
    """A full response refreshes the validator even if the file is identical."""
    content = load_fixture("library.json")
    mock_library_client.async_get_data.side_effect = [
        LibraryDownload(content, LIBRARY_ETAG),
        LibraryDownload(content, new_etag),
        LibraryDownload(content),
    ]

    await updater.get_library_updates()
    await updater.get_library_updates()
    await updater.get_library_updates()

    assert mock_library_client.async_get_data.await_args_list == [
        call(DEFAULT_LIBRARY_URL, etag=None),
        call(DEFAULT_LIBRARY_URL, etag=LIBRARY_ETAG),
        call(DEFAULT_LIBRARY_URL, etag=new_etag),
    ]


@pytest.mark.parametrize(
    "startup",
    [
        pytest.param(True, id="startup"),
        pytest.param(False, id="scheduled"),
    ],
)
async def test_download_failure(
    hass: HomeAssistant,
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    startup: bool,
) -> None:
    """Test both failed URLs leave the existing library and timestamp intact."""
    await updater.get_library_updates()
    last_update = hass.data[MY_KEY].library_last_update
    mock_library_client.async_get_data.reset_mock()
    mock_library_client.async_get_data.side_effect = LibraryUpdaterClientError

    await updater.get_library_updates(startup=startup)

    assert mock_library_client.async_get_data.await_args_list == [
        call(DEFAULT_LIBRARY_URL, etag=None),
        call(FALLBACK_LIBRARY_URL, etag=None),
    ]
    assert caplog.text.count("Unable to update library") == int(not startup)
    assert hass.data[MY_KEY].library_last_update == last_update
    library_path = Path(hass.config.path(STORAGE_DIR, "battery_notes", "library.json"))
    assert await hass.async_add_executor_job(library_path.read_text) == load_fixture(
        "library.json"
    )


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("invalid json", id="malformed"),
        pytest.param('{"devices": []}', id="missing-version"),
        pytest.param('{"version": 2}', id="unsupported-version"),
        pytest.param('{"version": "1", "devices": [{}]}', id="string-version"),
        pytest.param('{"version": 1}', id="missing-devices"),
        pytest.param('{"version": 1, "devices": []}', id="empty-devices"),
        pytest.param("[1]", id="not-an-object"),
    ],
)
async def test_invalid_download(
    hass: HomeAssistant,
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
    caplog: pytest.LogCaptureFixture,
    content: str,
) -> None:
    """Test invalid downloads preserve the last valid library."""
    mock_library_client.async_get_data.return_value = LibraryDownload(
        load_fixture("library.json"), LIBRARY_ETAG
    )
    await updater.get_library_updates()
    last_update = hass.data[MY_KEY].library_last_update
    mock_library_client.async_get_data.return_value = LibraryDownload(
        content, '"rejected"'
    )

    await updater.get_library_updates()

    assert "Library file is invalid" in caplog.text
    assert hass.data[MY_KEY].library_last_update == last_update
    library_path = Path(hass.config.path(STORAGE_DIR, "battery_notes", "library.json"))
    assert await hass.async_add_executor_job(library_path.read_text) == load_fixture(
        "library.json"
    )

    mock_library_client.async_get_data.reset_mock()
    mock_library_client.async_get_data.return_value = LibraryDownload(content=None)
    await updater.get_library_updates()
    mock_library_client.async_get_data.assert_awaited_once_with(
        DEFAULT_LIBRARY_URL, etag=LIBRARY_ETAG
    )


async def test_copy_schema(hass: HomeAssistant, updater: LibraryUpdater) -> None:
    """Test schema copying creates storage directories and preserves its content."""
    await updater.copy_schema()

    source = Path(__file__).parents[1] / "custom_components/battery_notes/schema.json"
    destination = Path(hass.config.path(STORAGE_DIR, "battery_notes", "schema.json"))
    assert await hass.async_add_executor_job(
        destination.read_bytes
    ) == await hass.async_add_executor_job(source.read_bytes)


@pytest.mark.parametrize(
    ("elapsed", "expected"),
    [
        pytest.param(None, True, id="never-updated"),
        pytest.param(timedelta(hours=22, minutes=59), False, id="recent"),
        pytest.param(timedelta(hours=23), True, id="exact-boundary"),
        pytest.param(timedelta(hours=24), True, id="overdue"),
    ],
)
@pytest.mark.usefixtures("freezer")
async def test_update_interval(
    hass: HomeAssistant,
    updater: LibraryUpdater,
    elapsed: timedelta | None,
    expected: bool,
) -> None:
    """Test the update interval includes the exact cutoff."""
    hass.data[MY_KEY].library_last_update = (
        dt_util.utcnow() - elapsed if elapsed is not None else None
    )
    assert await updater.time_to_update_library(23) is expected


async def test_update_interval_without_config(
    hass: HomeAssistant, updater: LibraryUpdater
) -> None:
    """Test the library can be updated without domain configuration."""
    del hass.data[MY_KEY]
    assert await updater.time_to_update_library(23)


async def test_update_interval_config_not_ready(updater: LibraryUpdater) -> None:
    """Test an initial load does not prevent downloading the library."""
    with patch.object(
        BatteryNotesDomainConfig,
        "library_last_update",
        new_callable=PropertyMock,
        side_effect=ConfigEntryNotReady,
    ):
        assert await updater.time_to_update_library(23)


@pytest.mark.parametrize(
    "enable_autodiscovery",
    [pytest.param(True, id="enabled"), pytest.param(False, id="disabled")],
)
async def test_daily_update(
    hass: HomeAssistant,
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
    freezer: FrozenDateTimeFactory,
    enable_autodiscovery: bool,
) -> None:
    """Test daily scheduling downloads, reloads, discovers, and unsubscribes."""
    freezer.move_to("2026-06-01 12:00:30+00:00")
    hass.data[MY_KEY].enable_autodiscovery = enable_autodiscovery
    library = Library(hass)
    hass.data[DATA_LIBRARY] = library
    with patch(
        "custom_components.battery_notes.library_updater.DiscoveryManager",
        autospec=True,
    ) as manager:
        unsubscribe = updater.async_start_daily_update()
        freezer.tick(timedelta(hours=23, minutes=59))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)

        mock_library_client.async_get_data.assert_awaited_once_with(
            DEFAULT_LIBRARY_URL, etag=None
        )
        assert library.is_loaded
        assert manager.call_count == int(enable_autodiscovery)
        assert manager.return_value.start_discovery.await_count == int(
            enable_autodiscovery
        )
        assert (
            manager.call_args_list
            == {
                True: [call(hass, hass.data[MY_KEY])],
                False: [],
            }[enable_autodiscovery]
        )

        unsubscribe()
        freezer.tick(timedelta(days=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        assert mock_library_client.async_get_data.await_count == 1


@pytest.mark.usefixtures("mock_library_client", "freezer")
async def test_timer_skips_recent_update(
    hass: HomeAssistant, updater: LibraryUpdater
) -> None:
    """Test a recent update skips downloads and library loading."""
    hass.data[MY_KEY].library_last_update = dt_util.utcnow()
    with patch.object(updater, "get_library_updates") as download:
        await updater.timer_update(dt_util.utcnow())
    download.assert_not_awaited()


@pytest.mark.parametrize(
    "updater_count",
    [pytest.param(1, id="same-instance"), pytest.param(2, id="separate-instances")],
)
async def test_concurrent_downloads(
    hass: HomeAssistant,
    updater: LibraryUpdater,
    mock_library_client: MagicMock,
    updater_count: int,
) -> None:
    """Test concurrent requests cannot download or write the library together."""
    updaters = [updater] + [LibraryUpdater(hass) for _ in range(updater_count - 1)]
    started = asyncio.Event()
    release = asyncio.Event()

    async def download(_url: str, *, etag: str | None = None) -> LibraryDownload:
        assert etag is None
        started.set()
        await release.wait()
        return LibraryDownload(load_fixture("library.json"))

    mock_library_client.async_get_data.side_effect = download
    first = asyncio.create_task(updaters[0].get_library_updates())
    await started.wait()
    second = asyncio.create_task(updaters[-1].get_library_updates())
    try:
        await asyncio.sleep(0)
        assert mock_library_client.async_get_data.await_count == 1
    finally:
        release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
    assert results == [None, None]
    assert mock_library_client.async_get_data.await_count == 2


async def test_client_download(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the client passes download headers and returns response text."""
    content = load_fixture("library.json")
    aioclient_mock.get(
        DEFAULT_LIBRARY_URL, text=content, headers={hdrs.ETAG: LIBRARY_ETAG}
    )
    client = LibraryUpdaterClient(async_get_clientsession(hass))

    assert await client.async_get_data(DEFAULT_LIBRARY_URL) == LibraryDownload(
        content, LIBRARY_ETAG
    )
    assert aioclient_mock.call_count == 1
    _, url, _, headers = aioclient_mock.mock_calls[0]
    assert str(url) == DEFAULT_LIBRARY_URL
    assert headers == HEADERS


async def test_client_not_modified(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a conditional request sends the original ETag and accepts a 304."""
    aioclient_mock.get(DEFAULT_LIBRARY_URL, status=304)
    client = LibraryUpdaterClient(async_get_clientsession(hass))

    assert await client.async_get_data(
        DEFAULT_LIBRARY_URL, etag=LIBRARY_ETAG
    ) == LibraryDownload(content=None)
    assert aioclient_mock.call_count == 1
    _, url, _, headers = aioclient_mock.mock_calls[0]
    assert str(url) == DEFAULT_LIBRARY_URL
    assert headers == {**HEADERS, hdrs.IF_NONE_MATCH: LIBRARY_ETAG}


@pytest.mark.parametrize(
    ("exception", "expected_type", "message"),
    [
        pytest.param(
            TimeoutError(),
            LibraryUpdaterClientCommunicationError,
            "Timeout error fetching information",
            id="timeout",
        ),
        pytest.param(
            aiohttp.ClientError(),
            LibraryUpdaterClientCommunicationError,
            "Error fetching information",
            id="client-error",
        ),
        pytest.param(
            socket.gaierror(),
            LibraryUpdaterClientCommunicationError,
            "Error fetching information",
            id="dns-error",
        ),
        pytest.param(
            RuntimeError(),
            LibraryUpdaterClientError,
            "Something really wrong happened!",
            id="unexpected-error",
        ),
    ],
)
async def test_client_failure(
    hass: HomeAssistant,
    exception: Exception,
    expected_type: type[LibraryUpdaterClientError],
    message: str,
) -> None:
    """Test transport failures retain their cause and expose the expected error."""
    session = async_get_clientsession(hass)
    client = LibraryUpdaterClient(session)
    with (
        patch.object(session, "request", side_effect=exception),
        pytest.raises(expected_type, match=message) as raised,
    ):
        await client.async_get_data(DEFAULT_LIBRARY_URL)
    assert raised.value.__cause__ is exception


@pytest.mark.parametrize(
    "status",
    [
        pytest.param(304, id="unsolicited-not-modified"),
        pytest.param(404, id="not-found"),
        pytest.param(500, id="server-error"),
    ],
)
async def test_client_http_failure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    """Test unsuccessful HTTP responses are rejected."""
    aioclient_mock.get(DEFAULT_LIBRARY_URL, status=status, text="error")
    client = LibraryUpdaterClient(async_get_clientsession(hass))
    with pytest.raises(LibraryUpdaterClientError) as raised:
        await client.async_get_data(DEFAULT_LIBRARY_URL)
    assert isinstance(raised.value.__cause__, LibraryUpdaterClientCommunicationError)
    assert str(raised.value.__cause__) == f"HTTP {status} error fetching information"
