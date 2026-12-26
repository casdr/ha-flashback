"""Decide when to fetch photos, and develop them afterwards."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components.bluetooth import (
    async_address_present,
    async_ble_device_from_address,
    async_last_service_info,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, CONF_PASSWORD
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .camera import CameraError, battery_level, fetch_photos, photos_left
from .const import (
    CONF_SSID,
    CONF_TOKEN,
    DEFAULT_PRESET,
    NO_PRESET,
    OPT_AUTOMATIC,
    OPT_PHOTOS_LEFT,
    OPT_PRESET,
    OPT_TO_DEVELOP,
)

_LOGGER = logging.getLogger(__name__)

CHECK_INTERVAL = timedelta(minutes=1)
# The camera cannot take photos while its WiFi is on, so wait until it is left alone.
QUIET_TIME = timedelta(minutes=5)
RETRY_TIME = timedelta(minutes=10)

FETCHING = "fetching"
READY = "ready"
OUT_OF_RANGE = "out_of_range"
STATUSES = [FETCHING, READY, OUT_OF_RANGE]

type FlashbackConfigEntry = ConfigEntry[PhotoSync]


class PhotoSync:
    """Moves photos from one camera to Home Assistant."""

    def __init__(self, hass: HomeAssistant, entry: FlashbackConfigEntry) -> None:
        """Initialize."""
        self._hass = hass
        self._entry = entry
        self._lock = asyncio.Lock()
        self._left: int | None = None
        self._left_since = dt_util.utcnow()
        self._not_before = dt_util.utcnow()
        self._listeners: list[CALLBACK_TYPE] = []
        self.last_fetch: datetime | None = None
        self.last_files: list[str] = []
        self.last_error: str | None = None
        media = Path(hass.config.media_dirs.get("local", "/media")) / "flashback"
        self.originals = media / "originals"
        self.edited = media / "edited"

    @property
    def automatic(self) -> bool:
        """Whether photos are fetched without pressing the button."""
        return bool(self._entry.options.get(OPT_AUTOMATIC, False))

    @property
    def preset(self) -> str:
        """The preset for new photos."""
        return str(self._entry.options.get(OPT_PRESET, DEFAULT_PRESET))

    @callback
    def set_option(self, key: str, value: Any) -> None:
        """Remember a setting across restarts."""
        self._hass.config_entries.async_update_entry(
            self._entry, options={**self._entry.options, key: value}
        )

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call the listener after every fetch."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def _update_listeners(self) -> None:
        for listener in self._listeners:
            listener()

    @property
    def _advertised(self) -> dict[int, bytes]:
        info = async_last_service_info(
            self._hass, self._entry.data[CONF_ADDRESS], connectable=True
        )
        return info.manufacturer_data if info else {}

    @property
    def photos_left(self) -> int | None:
        """How many photos still fit on the roll, if the camera was heard."""
        return photos_left(self._advertised)

    @property
    def battery(self) -> int | None:
        """The battery percentage, if the camera was heard."""
        return battery_level(self._advertised)

    @property
    def status(self) -> str:
        """Whether photos can be fetched now."""
        if self._lock.locked():
            return FETCHING
        address = self._entry.data[CONF_ADDRESS]
        present = async_address_present(self._hass, address, connectable=True)
        return READY if present else OUT_OF_RANGE

    async def async_check(self, now: datetime) -> None:
        """Fetch when there are new photos and the camera has been left alone."""
        left = self.photos_left
        if left is None:
            return
        if left != self._left:
            self._left, self._left_since = left, now
        if self._entry.options.get(OPT_PHOTOS_LEFT) not in (None, left):
            # Forget the old value: a new roll can come back to the same number.
            self.set_option(OPT_PHOTOS_LEFT, None)
        if (
            not self.automatic
            or self._lock.locked()
            or left == self._entry.options.get(OPT_PHOTOS_LEFT)
            or now - self._left_since < QUIET_TIME
            or now < self._not_before
        ):
            return
        try:
            await self.async_fetch()
        except HomeAssistantError as err:
            self._not_before = dt_util.utcnow() + RETRY_TIME
            _LOGGER.warning("Fetching photos failed, trying again later: %s", err)

    async def async_fetch(self) -> None:
        """Move all photos to Home Assistant and develop them."""
        if self._lock.locked():
            raise HomeAssistantError("Already fetching photos")
        try:
            async with self._lock:
                self._update_listeners()
                await self._fetch()
        finally:
            self._update_listeners()

    async def _fetch(self) -> None:
        left = self.photos_left
        try:
            saved = await self._move_photos()
        except (BleakError, CameraError, OSError, TimeoutError) as err:
            self.last_error = str(err) or type(err).__name__
            raise HomeAssistantError(self.last_error) from err
        self.last_error = None
        self.last_fetch = dt_util.utcnow()
        self.last_files = [path.name for path in saved]
        if left is not None:
            # Every deleted photo gives its place on the roll back.
            left += sum(path.suffix.lower() == ".dng" for path in saved)
            self.set_option(OPT_PHOTOS_LEFT, left)
        await self._develop()

    async def _move_photos(self) -> list[Path]:
        data = self._entry.data
        device = async_ble_device_from_address(
            self._hass, data[CONF_ADDRESS], connectable=True
        )
        if device is None:
            raise CameraError("The camera is not in range. Wind it and try again")
        client = await establish_connection(
            BleakClientWithServiceCache, device, self._entry.title
        )
        try:
            return await fetch_photos(
                client,
                async_get_clientsession(self._hass),
                self.originals,
                self._hass.async_add_executor_job,
                token=data[CONF_TOKEN],
                ssid=data[CONF_SSID],
                password=data[CONF_PASSWORD],
                on_saved=self._remember_to_develop,
            )
        finally:
            await client.disconnect()

    @callback
    def _remember_to_develop(self, saved: list[Path]) -> None:
        waiting = self._entry.options.get(OPT_TO_DEVELOP, [])
        new = [path.name for path in saved if path.suffix.lower() == ".dng"]
        self.set_option(OPT_TO_DEVELOP, list(dict.fromkeys([*waiting, *new])))

    async def _develop(self) -> None:
        """Make preset versions, one at a time because each takes a lot of memory."""
        preset = self.preset
        for name in self._entry.options.get(OPT_TO_DEVELOP, []):
            if preset != NO_PRESET:
                try:
                    await self._hass.async_add_executor_job(
                        self._develop_one, name, preset
                    )
                except FileNotFoundError:
                    _LOGGER.debug("%s is gone, so it is not developed", name)
                except Exception as err:  # pylint: disable=broad-exception-caught
                    _LOGGER.exception("Developing %s failed", name)
                    self.last_error = f"Developing {name} failed: {err}"
                    continue
            waiting = self._entry.options[OPT_TO_DEVELOP]
            self.set_option(
                OPT_TO_DEVELOP, [other for other in waiting if other != name]
            )

    def _develop_one(self, name: str, preset: str) -> None:
        # Imported here because scipy is slow to load.
        # pylint: disable-next=import-outside-toplevel
        from .film import save_preset  # noqa: PLC0415

        save_preset(self.originals / name, self.edited, preset)
