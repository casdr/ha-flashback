"""Bluetooth and HTTP protocol of the camera.

Deletes a photo only after all photos are safely stored, and never touches the firmware
endpoint.
Protocol: https://github.com/0ldMate/FlashFront/blob/HEAD/docs/camera-protocol.md
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from aiohttp import ClientError, ClientSession, ClientTimeout
from bleak.exc import BleakError

from .const import COMPANY_ID, MODELS

if TYPE_CHECKING:
    from bleak import BleakClient

_LOGGER = logging.getLogger(__name__)


def _char(short: str) -> str:
    return f"0000{short}-0000-1000-8000-00805f9b34fb"


USER_TOKEN = _char("fb00")
WIFI_MODE = _char("fb01")
WIFI_STATUS = _char("fb02")
CONNECT = _char("fb04")
SSID = _char("fb05")
PASSWORD = _char("fb06")

MODE_OFF = b"\x00"
MODE_STATION = b"\x01"
WIFI_TIMEOUT = 25
RETRY_DELAY = 1
ATTEMPTS = 4
COMPARE_BYTES = 1024 * 1024

# Runs a blocking function in a thread.
type Run = Callable[..., Awaitable[Any]]

# ESP-IDF wifi_err_reason_t values worth explaining.
WIFI_REASONS = {
    2: "authentication expired",
    15: "handshake timeout, usually a wrong password",
    201: "network not found, the camera only supports 2.4 GHz",
    202: "authentication failed, usually a wrong password",
    204: "handshake timeout, usually a wrong password",
}


LOCKED = (
    "The camera refused Home Assistant. It is probably locked to the Flashback app: "
    "press its reset button briefly and try again"
)


class CameraError(Exception):
    """Fetching photos failed in a way the user can act on."""


@dataclass
class Photo:
    """A photo on the camera."""

    path: str
    size: int | None

    @property
    def name(self) -> str:
        """File name, without any folder the camera reports."""
        return Path(self.path).name


def photos_left(manufacturer_data: dict[int, bytes]) -> int | None:
    """Return how many photos still fit on the roll; it changes with every photo.

    After the model: serial (4 bytes), variant (2), film type (4), photos left (2),
    battery (1), flags (1) and firmware version (4).
    """
    payload = manufacturer_data.get(COMPANY_ID, b"")
    return struct.unpack_from("<H", payload, 12)[0] if len(payload) >= 14 else None


def battery_level(manufacturer_data: dict[int, bytes]) -> int | None:
    """Return the battery percentage, which follows the photos left."""
    payload = manufacturer_data.get(COMPANY_ID, b"")
    return payload[14] if len(payload) >= 15 else None


def camera_model(manufacturer_data: dict[int, bytes]) -> str | None:
    """Return the model name, or None when this is not a Flashback camera."""
    payload = manufacturer_data.get(COMPANY_ID)
    if payload is None or len(payload) < 2:
        return None
    number = struct.unpack_from("<H", payload)[0]
    return MODELS.get(number, f"model {number}")


async def authenticate(client: BleakClient, token: str) -> None:
    """Send our token. The camera locks itself to the first one it sees."""
    try:
        await client.write_gatt_char(USER_TOKEN, token.encode(), response=True)
    except BleakError as err:
        if "authorization" in str(err).lower():
            raise CameraError(LOCKED) from err
        _LOGGER.debug("Token write failed, pairing first: %s", err)
    else:
        return
    try:
        # A Bluetooth proxy does not encrypt the link by itself like a phone does.
        await client.pair()
        await client.write_gatt_char(USER_TOKEN, token.encode(), response=True)
    except (BleakError, NotImplementedError) as err:
        raise CameraError(f"{LOCKED} ({err})") from err


async def join_wifi(client: BleakClient, ssid: str, password: str) -> str:
    """Put the camera on the WiFi and return its address."""
    for uuid, value in (
        (WIFI_MODE, MODE_STATION),
        (SSID, ssid.encode()),
        (PASSWORD, password.encode()),
        (CONNECT, b"\x01"),
    ):
        await client.write_gatt_char(uuid, value, response=True)

    reason = None
    deadline = asyncio.get_running_loop().time() + WIFI_TIMEOUT
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.5)
        status = bytes(await client.read_gatt_char(WIFI_STATUS))
        if len(status) >= 5 and status[0] == 1:
            address = ipaddress.IPv4Address(status[1:5])
            if not address.is_private:
                raise CameraError(f"The camera reported a public address: {address}")
            return str(address)
        if len(status) >= 2 and status[0] == 0 and status[1]:
            reason = status[1]
    detail = WIFI_REASONS.get(reason or 0, f"code {reason}")
    raise CameraError(f"The camera did not join the WiFi: {detail}")


class CameraHttp:
    """The web server the camera runs while it is on the WiFi."""

    def __init__(self, session: ClientSession, base: str) -> None:
        """Initialize."""
        self._session = session
        self._base = base

    async def _json(self, path: str) -> dict[str, Any]:
        async with self._session.get(
            self._base + quote(path), timeout=ClientTimeout(total=20)
        ) as response:
            response.raise_for_status()
            data: dict[str, Any] = await response.json(content_type=None)
            return data

    async def info(self) -> dict[str, Any]:
        """Return model and firmware, retrying while the web server starts."""
        for _ in range(4):
            try:
                return await self._json("/camera")
            except ClientError, TimeoutError:
                await asyncio.sleep(RETRY_DELAY)
        try:
            return await self._json("/camera")
        except (ClientError, TimeoutError) as err:
            raise CameraError(
                "The camera is on the WiFi, but Home Assistant cannot reach "
                f"{self._base}"
            ) from err

    async def photos(self) -> list[Photo]:
        """List the photos: originals (DNG) and JPGs the app did not process yet."""
        root = (await self._json("/files/"))["c"]
        folders = {"": root}
        if "UNPROCESSED_JPG" in root:
            folders["UNPROCESSED_JPG/"] = (await self._json("/files/UNPROCESSED_JPG/"))[
                "c"
            ]
        return [
            Photo(folder + name, entry.get("s"))
            for folder, entries in folders.items()
            for name, entry in sorted(entries.items())
            if entry.get("t") != "d" and name.lower().endswith((".dng", ".jpg"))
        ]

    async def download(self, photo: Photo, target: Path, run: Run) -> int:
        """Save a photo, only giving it its final name once it is complete."""
        unfinished = target.with_name(target.name + ".part")
        received = 0
        head = b""
        out = await run(unfinished.open, "wb")
        try:
            async with self._session.get(
                f"{self._base}/files/{quote(photo.path)}",
                timeout=ClientTimeout(total=None, sock_connect=10, sock_read=60),
            ) as response:
                response.raise_for_status()
                expected = photo.size or response.content_length
                async for chunk in response.content.iter_chunked(256 * 1024):
                    if len(head) < 4:
                        head += chunk[:4]
                    await run(out.write, chunk)
                    received += len(chunk)
            # The camera's copy is deleted later, so be sure this one is on disk.
            await run(out.flush)
            await run(os.fsync, out.fileno())
        finally:
            await run(out.close)
        if received != expected:
            raise CameraError(
                f"{photo.name} is incomplete: {received} of {expected} bytes"
            )
        magic = (
            (b"II*\0", b"MM\0*") if photo.name.lower().endswith(".dng") else b"\xff\xd8"
        )
        if not head.startswith(magic):
            raise CameraError(f"{photo.name} does not look like a photo")
        await run(unfinished.replace, target)
        return received

    async def is_same(self, photo: Photo, local: Path, run: Run) -> bool:
        """Compare the start of a photo with a local file.

        File numbers can start over, and every DNG has the same size.
        """
        if photo.size != (await run(local.stat)).st_size:
            return False
        with await run(local.open, "rb") as file:
            expected = await run(file.read, COMPARE_BYTES)
        async with self._session.get(
            f"{self._base}/files/{quote(photo.path)}", timeout=ClientTimeout(total=60)
        ) as response:
            response.raise_for_status()
            start: bytes = await response.content.readexactly(len(expected))
            return bool(start == expected)

    async def delete(self, photo: Photo) -> None:
        """Delete a photo from the camera."""
        async with self._session.delete(
            f"{self._base}/files/{quote(photo.path)}", timeout=ClientTimeout(total=20)
        ) as response:
            # The camera may already have removed the JPG along with its DNG.
            if response.status != 404:
                response.raise_for_status()

    async def terminate(self) -> None:
        """End the WiFi session."""
        async with self._session.post(
            f"{self._base}/terminate", timeout=ClientTimeout(total=5)
        ):
            pass


async def _retry[T](action: Callable[[], Awaitable[T]]) -> T:
    """Try again: the camera sometimes answers 500 and works a moment later."""
    for attempt in range(ATTEMPTS):
        try:
            return await action()
        except (
            CameraError,
            ClientError,
            TimeoutError,
            asyncio.IncompleteReadError,
        ) as err:
            if attempt == ATTEMPTS - 1:
                raise
            _LOGGER.debug("Trying again: %s", err or type(err).__name__)
            await asyncio.sleep(RETRY_DELAY)
    raise AssertionError("unreachable")


async def _save(http: CameraHttp, photo: Photo, folder: Path, run: Run) -> Path:
    """Store a photo, never overwriting a different one with the same name."""
    name = Path(photo.name)
    target = folder / name
    number = 2
    while await run(target.exists):
        if await _retry(partial(http.is_same, photo, target, run)):
            return target
        target = folder / f"{name.stem}_{number}{name.suffix}"
        number += 1
    await _retry(partial(http.download, photo, target, run))
    return target


async def _delete(http: CameraHttp, photos: list[Photo]) -> None:
    """Delete photos, checking after the first one that it really works."""
    for index, photo in enumerate(photos):
        await _retry(partial(http.delete, photo))
        if index == 0 and photo.path in {
            left.path for left in await _retry(http.photos)
        }:
            raise CameraError(f"The camera did not delete {photo.name}")


async def fetch_photos(  # noqa: PLR0913  # pylint: disable=too-many-arguments
    client: BleakClient,
    session: ClientSession,
    folder: Path,
    run: Run,
    *,
    token: str,
    ssid: str,
    password: str,
    on_saved: Callable[[list[Path]], None],
) -> list[Path]:
    """Move all photos from the camera to the folder and return the files.

    on_saved is called when everything is stored, before anything is deleted.
    """
    await authenticate(client, token)
    http = None
    try:
        address = await join_wifi(client, ssid, password)
        # Bluetooth stays connected: dropping it ends the WiFi session.
        http = CameraHttp(session, f"http://{address}")
        info = await http.info()
        photos = await _retry(http.photos)
        _LOGGER.info(
            "Camera at %s, firmware %s, %d files",
            address,
            info.get("firmwareVersion"),
            len(photos),
        )
        await run(lambda: folder.mkdir(parents=True, exist_ok=True))
        saved = [await _save(http, photo, folder, run) for photo in photos]
        on_saved(saved)
        await _delete(http, photos)
    except (ClientError, TimeoutError, asyncio.IncompleteReadError) as err:
        raise CameraError(
            f"The WiFi transfer failed: {err or type(err).__name__}"
        ) from err
    finally:
        # The camera cannot take photos while its WiFi is on.
        if http is not None:
            try:
                await http.terminate()
            except ClientError, TimeoutError:
                _LOGGER.debug("Terminate request failed")
        try:
            await client.write_gatt_char(WIFI_MODE, MODE_OFF, response=True)
        except BleakError, TimeoutError:
            _LOGGER.debug("Could not turn off the WiFi over Bluetooth")
    return saved
