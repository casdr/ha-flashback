"""Test the integration against a simulated camera."""

# pylint: disable=missing-docstring,unused-argument,redefined-outer-name
# pylint: disable=import-outside-toplevel,too-many-locals,too-many-statements

import json
import re
import struct
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
import pytest
from bleak.exc import BleakError
from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from PIL import Image
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.flashback import camera, film
from custom_components.flashback.diagnostics import (
    async_get_config_entry_diagnostics,
)

BASE = "http://192.168.1.50"
ADDRESS = "AA:BB:CC:DD:EE:FF"
DATA = {
    "address": ADDRESS,
    "token": "0123456789abcdef",
    "ssid": "home",
    "password": "pw",
}
SWITCH = "switch.flashback_automatic_fetch"
SELECT = "select.flashback_preset"
JPG = b"\xff\xd8" + b"y" * 5000


def make_dng(level: int, width: int = 64, height: int = 48) -> bytes:
    """Make a flat grey photo in the camera's format: packed 10-bit, no compression."""
    group = sum(level << (30 - 10 * i) for i in range(4)).to_bytes(5, "big")
    entries = [(256, width), (257, height), (258, 10), (259, 1), (273, 2048)]
    head = b"II*\0" + struct.pack("<IH", 8, len(entries))
    head += b"".join(struct.pack("<HHII", tag, 4, 1, value) for tag, value in entries)
    return head.ljust(2048, b"\0") + group * (width * height // 4)


DNG = make_dng(400)


class FakeClient:
    """The Bluetooth side of the camera."""

    def __init__(self):
        self.writes = []
        self.status = bytes([1, 192, 168, 1, 50])
        self.errors = []
        self.pair = AsyncMock()
        self.disconnect = AsyncMock()

    async def write_gatt_char(self, uuid, value, response=None):
        if uuid == camera.USER_TOKEN and self.errors:
            raise BleakError(self.errors.pop(0))
        self.writes.append((uuid, value))

    async def read_gatt_char(self, uuid):
        return bytearray(self.status)


class FakeHttp:
    """The web server of the camera."""

    def __init__(self):
        self.files = {"A_1.dng": DNG, "UNPROCESSED_JPG/A_1.JPG": JPG}
        self.failures = {}
        self.log = []
        self.can_delete = True
        self.truncate = False

    async def handle(self, method, url, data):
        path = url.path
        self.log.append((method, path))
        if self.failures.get((method, path)):
            self.failures[method, path] -= 1
            return AiohttpClientMockResponse(method, url, status=500)
        name = path.removeprefix("/files/")
        body = b""
        if path == "/camera":
            body = json.dumps({"firmwareVersion": "0.9.6"}).encode()
        elif path in {"/files/", "/files/UNPROCESSED_JPG/"}:
            entries = {"UNPROCESSED_JPG": {"t": "d"}, "x.txt": {"t": "f", "s": 1}}
            if name:
                entries = {}
            for file, content in self.files.items():
                if file.startswith(name) and "/" not in (
                    rest := file.removeprefix(name)
                ):
                    entries[rest] = {"t": "f", "s": len(content)}
            body = json.dumps({"c": entries}).encode()
        elif method.lower() == "delete":
            if name not in self.files:
                return AiohttpClientMockResponse(method, url, status=404)
            if self.can_delete:
                del self.files[name]
        elif name in self.files:
            body = self.files[name][: 100 if self.truncate else None]
        return AiohttpClientMockResponse(method, url, response=body)

    @property
    def deleted(self):
        return [path for method, path in self.log if method.lower() == "delete"]


@pytest.fixture(autouse=True)
def _integration(enable_custom_integrations):
    """Load the integration from this folder."""


@pytest.fixture
def client():
    return FakeClient()


@pytest.fixture
def http(aioclient_mock):
    fake = FakeHttp()
    for method in ("get", "post", "delete"):
        getattr(aioclient_mock, method)(re.compile(BASE), side_effect=fake.handle)
    return fake


def advertisement(left):
    payload = struct.pack(
        "<HIHIHBB4s", 310, 123456789, 0, 7, left, 89, 2, b"\0\0\x09\x06"
    )
    return SimpleNamespace(address=ADDRESS, manufacturer_data={3094: payload})


@pytest.fixture
async def entry(hass, client, http, tmp_path):
    """Set up the camera, with nothing on Bluetooth yet."""
    hass.config.media_dirs = {"local": str(tmp_path)}
    entry = MockConfigEntry(domain="flashback", title="Flashback", data=DATA)
    entry.add_to_hass(hass)
    sync = "custom_components.flashback.sync"
    sensor = "custom_components.flashback.sensor"
    with (
        patch("homeassistant.setup.async_process_deps_reqs", return_value=None),
        patch(f"{sync}.async_ble_device_from_address", return_value=object()),
        patch(f"{sync}.async_last_service_info", return_value=None) as info,
        patch(f"{sync}.async_address_present", return_value=False) as present,
        patch(f"{sync}.establish_connection", return_value=client),
        patch(f"{sensor}.async_register_callback") as register,
        patch(f"{sensor}.async_track_unavailable"),
        patch.object(camera, "WIFI_TIMEOUT", 1.2),
        patch.object(camera, "RETRY_DELAY", 0),
    ):
        hass.config.components.add("bluetooth_adapters")
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entry.info, entry.present, entry.register = info, present, register
        yield entry


@pytest.fixture
def press(hass, entry):
    async def _press():
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.flashback_fetch_photos"},
            blocking=True,
        )

    return _press


def files(tmp_path):
    root = tmp_path / "flashback"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


async def test_moves_and_develops(hass, press, client, http, tmp_path):
    await press()
    assert files(tmp_path) == [
        "edited/A_1_disp.jpg",
        "originals/A_1.JPG",
        "originals/A_1.dng",
    ]
    assert (tmp_path / "flashback/originals/A_1.dng").read_bytes() == DNG
    assert (tmp_path / "flashback/originals/A_1.JPG").read_bytes() == JPG
    assert Image.open(tmp_path / "flashback/edited/A_1_disp.jpg").size == (32, 24)
    assert http.files == {}
    first_delete = next(
        i for i, call in enumerate(http.log) if call[0].lower() == "delete"
    )
    assert all(path != "/files/A_1.dng" for _, path in http.log[first_delete + 1 :])
    assert ("/terminate") in [path for _, path in http.log]
    assert client.writes == [
        (camera.USER_TOKEN, b"0123456789abcdef"),
        (camera.WIFI_MODE, b"\x01"),
        (camera.SSID, b"home"),
        (camera.PASSWORD, b"pw"),
        (camera.CONNECT, b"\x01"),
        (camera.WIFI_MODE, b"\x00"),
    ]
    client.disconnect.assert_awaited_once()
    state = hass.states.get(SWITCH)
    assert state.attributes["last_files"] == ["A_1.dng", "A_1.JPG"]
    assert state.attributes["last_error"] is None


async def test_uses_the_chosen_preset(hass, press, tmp_path):
    for option, expected in (("monochrome", 1), ("none", 1)):
        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": SELECT, "option": option},
            blocking=True,
        )
        await press()
        assert hass.states.get(SELECT).state == option
        assert len(list((tmp_path / "flashback/edited").glob("*"))) == expected
    assert "edited/A_1_mono.jpg" in files(tmp_path)


async def test_knows_that_deleting_frees_the_roll(press, entry, http):
    entry.info.return_value = advertisement(26)
    await press()
    assert http.files == {}
    assert entry.options["photos_left"] == 27


async def test_does_not_download_a_stored_photo_again(press, http, tmp_path):
    originals = tmp_path / "flashback/originals"
    originals.mkdir(parents=True)
    (originals / "A_1.dng").write_bytes(DNG)
    await press()
    assert "originals/A_1_2.dng" not in files(tmp_path)
    assert http.files == {}


async def test_keeps_a_different_photo_with_the_same_name(press, http, tmp_path):
    originals = tmp_path / "flashback/originals"
    originals.mkdir(parents=True)
    other = make_dng(300)
    assert len(other) == len(DNG)
    (originals / "A_1.dng").write_bytes(other)
    await press()
    assert (originals / "A_1.dng").read_bytes() == other
    assert (originals / "A_1_2.dng").read_bytes() == DNG
    assert "edited/A_1_2_disp.jpg" in files(tmp_path)


async def test_retries_errors(press, http, tmp_path):
    http.failures = {("get", "/files/A_1.dng"): 2, ("GET", "/files/A_1.dng"): 2}
    await press()
    assert (tmp_path / "flashback/originals/A_1.dng").read_bytes() == DNG


@pytest.mark.parametrize("problem", ["truncate", "error", "not_a_photo"])
async def test_deletes_nothing_when_a_photo_fails(
    press, client, http, tmp_path, problem
):
    if problem == "truncate":
        http.truncate = True
    elif problem == "error":
        path = "/files/UNPROCESSED_JPG/A_1.JPG"
        http.failures = {("get", path): 9, ("GET", path): 9}
    else:
        http.files["UNPROCESSED_JPG/A_1.JPG"] = b"nonsense"
    with pytest.raises(HomeAssistantError):
        await press()
    assert http.deleted == []
    assert len(http.files) == 2
    assert client.writes[-1] == (camera.WIFI_MODE, b"\x00")


async def test_stops_when_deleting_does_not_work(press, http):
    http.can_delete = False
    with pytest.raises(HomeAssistantError, match="did not delete"):
        await press()
    assert len(http.deleted) == 1


async def test_a_failed_preset_is_made_later(press, entry, tmp_path):
    with patch.object(film, "develop", side_effect=MemoryError):
        await press()
    assert entry.options["to_develop"] == ["A_1.dng"]
    assert "originals/A_1.dng" in files(tmp_path)
    await press()
    assert entry.options["to_develop"] == []
    assert "edited/A_1_disp.jpg" in files(tmp_path)


async def test_pairs_when_the_link_must_be_encrypted(press, client):
    client.errors = ["insufficient authentication"]
    await press()
    client.pair.assert_awaited_once()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"errors": ["Insufficient authorization"]}, "reset button"),
        ({"status": bytes([0, 201])}, "2.4 GHz"),
        ({"status": bytes([1, 8, 8, 8, 8])}, "public address"),
    ],
)
async def test_explains_failures(hass, press, client, change, message):
    vars(client).update(change)
    with pytest.raises(HomeAssistantError, match=message):
        await press()
    client.disconnect.assert_awaited_once()
    client.pair.assert_not_awaited()
    assert message in hass.states.get(SWITCH).attributes["last_error"]


async def test_fetches_automatically(hass, entry, freezer):
    async def minutes(count):
        for _ in range(count):
            freezer.tick(timedelta(minutes=1))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done(wait_background_tasks=True)

    def fetches():
        return fetch.await_count

    # Only the timing matters here: waiting for WiFi never ends on a frozen clock.
    fetch = AsyncMock(return_value=[])
    patcher = patch("custom_components.flashback.sync.fetch_photos", fetch)
    patcher.start()
    entry.async_on_unload(patcher.stop)
    await minutes(10)
    assert fetches() == 0  # out of range
    entry.info.return_value = advertisement(23)
    await minutes(10)
    assert fetches() == 0  # off by default
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
    )
    entry.info.return_value = advertisement(24)
    await minutes(4)
    entry.info.return_value = advertisement(22)  # still taking photos
    await minutes(5)
    assert fetches() == 0
    await minutes(2)
    assert fetches() == 1
    await minutes(30)
    assert fetches() == 1  # nothing new
    entry.info.return_value = advertisement(27)  # a new roll, back to 22 photos left
    await minutes(1)
    entry.info.return_value = advertisement(22)
    fetch.side_effect = camera.CameraError("no WiFi")
    await minutes(7)
    assert fetches() == 2
    await minutes(5)
    assert fetches() == 2  # waits after a failure
    fetch.side_effect = None
    await minutes(7)
    assert fetches() == 3
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
    )
    entry.info.return_value = advertisement(21)
    await minutes(20)
    assert fetches() == 3


async def test_sensors(hass, press, entry):
    def state(key):
        return hass.states.get(f"sensor.flashback_{key}").state

    def advertise():
        for call in entry.register.call_args_list:
            call.args[1](None, None)

    assert state("status") == "out_of_range"
    assert state("photos_left") == state("battery") == state("last_fetch") == "unknown"
    entry.info.return_value = advertisement(23)
    entry.present.return_value = True
    advertise()
    assert [state(k) for k in ("status", "photos_left", "battery")] == [
        "ready",
        "23",
        "89",
    ]
    seen = []
    entry.async_on_unload(
        hass.bus.async_listen(
            "state_changed",
            lambda event: seen.append(event.data["new_state"].state),
        )
    )
    await press()
    await hass.async_block_till_done()
    assert "fetching" in seen
    assert state("status") == "ready"
    assert state("last_fetch") != "unknown"
    # Not wound any more: keep showing the last known values.
    entry.info.return_value = None
    entry.present.return_value = False
    advertise()
    assert [state(k) for k in ("status", "photos_left", "battery")] == [
        "out_of_range",
        "23",
        "89",
    ]


async def test_shows_the_last_values_after_a_restart(hass, client, http, tmp_path):
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State("sensor.flashback_photos_left", "21"),
                {"native_value": 21, "native_unit_of_measurement": None},
            )
        ],
    )
    sensor = "custom_components.flashback.sensor"
    entry = MockConfigEntry(domain="flashback", title="Flashback", data=DATA)
    entry.add_to_hass(hass)
    with (
        patch("homeassistant.setup.async_process_deps_reqs", return_value=None),
        patch(
            "custom_components.flashback.sync.async_last_service_info",
            return_value=None,
        ),
        patch(
            "custom_components.flashback.sync.async_address_present", return_value=False
        ),
        patch(f"{sensor}.async_register_callback"),
        patch(f"{sensor}.async_track_unavailable"),
    ):
        hass.config.components.add("bluetooth_adapters")
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert hass.states.get("sensor.flashback_photos_left").state == "21"


async def test_diagnostics_hide_the_network(hass, entry):
    shown = str(await async_get_config_entry_diagnostics(hass, entry))
    assert "firmware" not in shown
    for secret in (ADDRESS, *(DATA[key] for key in ("token", "ssid"))):
        assert f"'{secret}'" not in shown
    assert "'pw'" not in shown
    assert "out_of_range" in shown


def test_reads_the_real_advertisement():
    data = bytes.fromhex("360115cd5b070000070000001600590200000906")
    assert camera.photos_left({3094: data}) == 22
    assert camera.photos_left({76: data}) is None
    assert camera.battery_level({3094: data}) == 89
    assert camera.battery_level({76: data}) is None


@pytest.mark.parametrize("preset", film.PRESETS)
def test_presets_give_a_sane_picture(tmp_path, preset):
    (tmp_path / "a.dng").write_bytes(make_dng(100))
    (tmp_path / "b.dng").write_bytes(make_dng(400))
    dark, light = (film.develop(tmp_path / n, preset) for n in ("a.dng", "b.dng"))
    assert dark.shape == (24, 32, 3)
    assert np.mean(dark) + 10 < np.mean(light)


async def test_config_flow(hass):
    hass.config.components.add("bluetooth_adapters")
    with (
        patch(
            "custom_components.flashback.config_flow.async_discovered_service_info",
            return_value=[advertisement(27)],
        ),
        patch("homeassistant.setup.async_process_deps_reqs", return_value=None),
        patch("custom_components.flashback.async_setup_entry", return_value=True),
    ):
        flow = await hass.config_entries.flow.async_init(
            "flashback", context={"source": SOURCE_USER}
        )
        assert flow["step_id"] == "wifi"
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"ssid": "é" * 17, "password": "pw"}
        )
        assert flow["errors"] == {"ssid": "invalid_ssid"}
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"ssid": "home", "password": "pw"}
        )
    assert flow["title"] == "Flashback ONE35 V2"
    assert flow["data"]["address"] == ADDRESS
    assert len(flow["data"]["token"]) == 16
